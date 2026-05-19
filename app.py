import hashlib
import json
import os
import re
import sqlite3
from datetime import datetime

from flask import Flask, render_template, request, jsonify
from openai import OpenAI
from PyPDF2 import PdfReader

app = Flask(__name__)
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.jinja_env.auto_reload = True

DB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
DB_PATH = os.path.join(DB_DIR, "job_matcher.db")

DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_MODEL = "deepseek-v4-pro"

# In-memory match result cache: hash → (jd_obj, resume_obj, match_obj)
_match_cache = {}


SENSITIVE_PATTERNS = [
    r"习近平", r"习近平", r"李克强", r"政治敏感", r"台独", r"藏独", r"疆独",
    r"法轮功", r"六四", r"色情", r"赌博", r"毒品", r"枪支",
    r"暴恐", r"颠覆国家", r"分裂国家",
]


def get_db():
    os.makedirs(DB_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    conn = get_db()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS config (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS match_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            mode TEXT NOT NULL,
            job_title TEXT NOT NULL,
            total_score REAL NOT NULL,
            match_data TEXT NOT NULL
        );
    """)
    conn.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('active_matches', '0')")
    conn.commit()
    conn.close()


def get_config(key):
    conn = get_db()
    row = conn.execute("SELECT value FROM config WHERE key = ?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else None


def set_config(key, value):
    conn = get_db()
    conn.execute(
        "INSERT INTO config (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()
    conn.close()


def get_client():
    api_key = get_config("api_key")
    if not api_key:
        return None
    return OpenAI(api_key=api_key, base_url=DEEPSEEK_BASE_URL)


def check_sensitive(text):
    for pattern in SENSITIVE_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE):
            return True
    return False


MAX_CONCURRENT = 2


def _acquire_slot():
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT value FROM config WHERE key = 'active_matches'").fetchone()
        active = int(row["value"]) if row else 0
        if active >= MAX_CONCURRENT:
            conn.execute("ROLLBACK")
            return False
        conn.execute("UPDATE config SET value = ? WHERE key = 'active_matches'", (str(active + 1),))
        conn.execute("COMMIT")
        return True
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        return False
    finally:
        conn.close()


def _release_slot():
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT value FROM config WHERE key = 'active_matches'").fetchone()
        if row:
            active = int(row["value"])
            if active > 0:
                conn.execute("UPDATE config SET value = ? WHERE key = 'active_matches'", (str(active - 1),))
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
    finally:
        conn.close()


def call_deepseek(system_prompt, user_prompt, max_tokens=2048, temperature=0.3, seed=None):
    client = get_client()
    if not client:
        raise ValueError("API Key 未配置")
    kwargs = dict(
        model=DEEPSEEK_MODEL,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        temperature=temperature,
        max_tokens=max_tokens,
    )
    if seed is not None:
        kwargs["seed"] = seed
    resp = client.chat.completions.create(**kwargs)
    content = resp.choices[0].message.content.strip()
    if content.startswith("```json"):
        content = content[7:]
    if content.startswith("```"):
        content = content[3:]
    if content.endswith("```"):
        content = content[:-3]
    return content.strip()


# ==== ROUTES ====


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/config", methods=["GET", "POST"])
def handle_config():
    if request.method == "GET":
        has_key = bool(get_config("api_key"))
        return jsonify({"has_api_key": has_key})
    else:
        data = request.get_json()
        api_key = (data.get("api_key") or "").strip()
        if not api_key:
            return jsonify({"error": "API Key 不能为空"}), 400
        set_config("api_key", api_key)
        return jsonify({"success": True})


@app.route("/api/match", methods=["POST"])
def do_match():
    try:
        data = request.get_json()
        if not data:
            return jsonify({"error": "请求数据为空"}), 400

        jd_text = (data.get("jd_text") or "").strip()
        resume_text = (data.get("resume_text") or "").strip()
        mode = data.get("mode", "job_seeker")

        # --- validation ---
        if not jd_text:
            return jsonify({"error": "请粘贴完整岗位JD内容"}), 400
        if len(jd_text) < 200:
            return jsonify({"error": "JD内容过短，请补充完整岗位职责与要求"}), 400
        if len(jd_text) > 3000:
            return jsonify({"error": "JD内容过长，请精简至3000字以内"}), 400

        if not resume_text:
            return jsonify({"error": "请粘贴完整简历内容"}), 400
        if len(resume_text) < 200:
            return jsonify({"error": "简历内容过短，请补充完整经历信息"}), 400
        if len(resume_text) > 5000:
            return jsonify({"error": "简历内容过长，请精简至5000字以内"}), 400

        if check_sensitive(jd_text) or check_sensitive(resume_text):
            return jsonify({"error": "内容包含违规信息，请重新输入"}), 400

        # --- Queue check ---
        if not _acquire_slot():
            return jsonify({"queued": True, "message": "当前排队中，请稍候，正在依次处理请求～"})

        try:
            # --- Check cache ---
            cache_key = hashlib.md5((jd_text + "|||" + resume_text + "|||" + mode).encode("utf-8")).hexdigest()
            cached = _match_cache.get(cache_key)
            if cached:
                return jsonify(cached)

            # --- Single unified API call ---
            raw = call_deepseek(
                "你是一位资深招聘评估专家。严格按JSON格式输出，不要输出任何其他内容。",
                _build_unified_prompt(jd_text, resume_text, mode),
                max_tokens=4096,
                temperature=0,
                seed=42,
            )
            result = _safe_json_parse(raw)
            if not result:
                return jsonify({"error": "AI返回格式异常，请稍后重试"}), 500

            jd_obj = result.get("jd_parsed")
            resume_obj = result.get("resume_parsed")
            match_obj = result.get("match_result")

            if not jd_obj or not jd_obj.get("job_title"):
                return jsonify({"error": "JD解析失败，请检查内容后重试"}), 400
            if not resume_obj:
                return jsonify({"error": "简历解析失败，请检查内容后重试"}), 400
            if not match_obj or "matching_matrix" not in match_obj:
                return jsonify({"error": "匹配计算失败，请稍后重试"}), 400

            # Validate total_score
            mm = match_obj.get("matching_matrix", {})
            scores = [
                mm.get("skill_match", 0),
                mm.get("experience_match", 0),
                mm.get("education_match", 0),
                mm.get("project_match", 0),
            ]
            total_score = round(sum(scores) / 4, 1)
            mm["total_score"] = total_score

            # --- Save history ---
            job_title = jd_obj.get("job_title", "未知岗位")
            try:
                conn = get_db()
                conn.execute(
                    "INSERT INTO match_history (mode, job_title, total_score, match_data) VALUES (?, ?, ?, ?)",
                    (mode, job_title, total_score, json.dumps(match_obj, ensure_ascii=False)),
                )
                conn.commit()
                conn.close()
            except Exception:
                pass

            result = {
                "jd_parsed": jd_obj,
                "resume_parsed": resume_obj,
                "match_result": match_obj,
            }
            _match_cache[cache_key] = result
            return jsonify(result)

        finally:
            _release_slot()

    except ValueError as e:
        msg = str(e)
        if "API Key" in msg:
            return jsonify({"error": "请先配置 DeepSeek API Key"}), 401
        return jsonify({"error": f"AI服务调用失败：{msg}"}), 500
    except Exception as e:
        return jsonify({"error": f"网络波动，请稍后重试：{str(e)}"}), 500


@app.route("/api/history", methods=["GET"])
def get_history():
    conn = get_db()
    rows = conn.execute(
        "SELECT id, created_at, mode, job_title, total_score FROM match_history ORDER BY id DESC LIMIT 50"
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route("/api/history/<int:hid>", methods=["GET"])
def get_history_detail(hid):
    conn = get_db()
    row = conn.execute("SELECT * FROM match_history WHERE id = ?", (hid,)).fetchone()
    conn.close()
    if not row:
        return jsonify({"error": "记录不存在"}), 404
    d = dict(row)
    d["match_data"] = json.loads(d["match_data"])
    return jsonify(d)


@app.route("/api/history", methods=["DELETE"])
def clear_history():
    conn = get_db()
    conn.execute("DELETE FROM match_history")
    conn.commit()
    conn.close()
    return jsonify({"success": True})


# ==== FILE PARSING ====

ALLOWED_EXTENSIONS = {".txt", ".pdf"}
MAX_FILE_SIZE = 10 * 1024 * 1024  # 10MB


@app.route("/api/parse-file", methods=["POST"])
def parse_file():
    try:
        if "file" not in request.files:
            return jsonify({"error": "未检测到文件，请重新选择"}), 400

        file = request.files["file"]
        if not file.filename:
            return jsonify({"error": "文件名为空，请重新选择"}), 400

        # File size check
        file.seek(0, os.SEEK_END)
        size = file.tell()
        file.seek(0)
        if size > MAX_FILE_SIZE:
            return jsonify({"error": "文件过大（超过10MB），请精简后上传"}), 400
        if size == 0:
            return jsonify({"error": "文件内容为空，请检查文件"}), 400

        ext = os.path.splitext(file.filename)[1].lower()
        if ext not in ALLOWED_EXTENSIONS:
            return jsonify({"error": f"不支持的文件格式（{ext}），请上传 .txt 或 .pdf 文件"}), 400

        raw = file.read()

        if ext == ".pdf":
            text = _parse_pdf(raw)
        else:
            text = _parse_txt(raw)

        if not text or not text.strip():
            return jsonify({"error": "无法从文件中提取文字，请确认文件包含可复制文字（非扫描件）"}), 400

        text = text.strip()
        return jsonify({"text": text, "length": len(text), "filename": file.filename})

    except Exception as e:
        return jsonify({"error": f"文件解析失败：{str(e)}"}), 500


def _parse_pdf(raw_bytes):
    """Extract text from PDF bytes using PyPDF2."""
    import io
    reader = PdfReader(io.BytesIO(raw_bytes))
    parts = []
    for page in reader.pages:
        content = page.extract_text()
        if content:
            parts.append(content)
    return "\n".join(parts)


def _parse_txt(raw_bytes):
    """Decode TXT bytes with encoding detection."""
    # BOM detection
    if len(raw_bytes) >= 3 and raw_bytes[:3] == b"\xEF\xBB\xBF":
        return raw_bytes[3:].decode("utf-8", errors="replace")
    if len(raw_bytes) >= 2 and raw_bytes[:2] == b"\xFF\xFE":
        return raw_bytes[2:].decode("utf-16-le", errors="replace")
    if len(raw_bytes) >= 2 and raw_bytes[:2] == b"\xFE\xFF":
        return raw_bytes[2:].decode("utf-16-be", errors="replace")

    # Try UTF-8 first
    try:
        text = raw_bytes.decode("utf-8")
        if "�" not in text:
            return text
    except UnicodeDecodeError:
        pass

    # Try Chinese encodings
    for enc in ["gb18030", "gbk", "gb2312"]:
        try:
            text = raw_bytes.decode(enc)
            if "�" not in text:
                return text
        except (UnicodeDecodeError, UnicodeError):
            continue

    # Last resort
    return raw_bytes.decode("utf-8", errors="replace")


# ==== PROMPT BUILDERS ====


def _build_unified_prompt(jd_text, resume_text, mode):
    if mode == "hr":
        sug = "HR模式不需要生成建议，suggestions所有字段填空字符串"
    else:
        sug = "仅对得分<70的维度给出1条具体可执行建议。维度>=70则对应字段填[无需优化]。所有维度>=70则在skills字段填[各维度匹配良好，无需大幅优化]"

    return f"""请一次性完成以下全部任务，严格按JSON格式输出。

【任务1：解析JD】
从JD中提取：
- job_title: 岗位名称
- skill_requirements: 核心技能要求列表，3-8项
- experience_requirements: 工作经验要求，一句话概括
- education_requirements: 学历及专业要求，一句话概括
- project_requirements: 项目经验要求，一句话概括，无明确要求填[不限]

【任务2：解析简历】
从简历中提取：
- skills: 技能列表，3-8项
- experience: 工作/实习经验概括，一句话总结
- education: 教育背景（学校+专业+学历）
- projects: 项目经历列表，1-3项（每项含项目名+简短描述），无则填空数组

【任务3：四维匹配评估】
基于任务1和任务2，严格按以下客观标准打分（0-100整数）：

skill_match（技能匹配）：
- 90-100：核心技能高度重合，候选人掌握的技能覆盖JD要求的80%以上
- 75-89：核心技能大部分重合，覆盖JD要求的60%-80%
- 60-74：部分技能重合，覆盖JD要求的40%-60%
- 40-59：少量技能重合，覆盖JD要求的20%-40%
- <40：技能基本不匹配，覆盖不足20%

experience_match（经验匹配）：
- 90-100：候选人经验完全对口，年限和行业均符合JD要求
- 75-89：经验较为对口，年限略少但行业匹配
- 60-74：经验部分相关，行业或年限有一项偏差较大
- 40-59：经验相关性低，需转行或从零培养
- <40：经验完全不相关

education_match（学历匹配）：
- 90-100：学历和专业均完全符合JD要求
- 75-89：学历符合但专业略偏，或专业对口但学历差一档
- 60-74：学历或专业有一项明显不达标
- 40-59：学历和专业均不达标但有一定相关性
- <40：学历和专业完全不相关

project_match（项目匹配）：
- 90-100：有高度相关的落地项目，规模和内容均符合JD要求
- 75-89：有相关项目经验但规模或深度略不足
- 60-74：项目经验部分相关，或仅有课程/竞赛类项目
- 40-59：项目经验弱相关，缺乏实际落地经验
- <40：无相关项目经验

评分参考：90-100高度匹配，75-89良好，60-74基本，40-59一般，<40低

【任务4：亮点、总结、建议】
- highlights: 2-3条最突出匹配点，简洁具体。匹配度都不高则单条[匹配度一般，无明显亮点]
- summary: >=85填[高度匹配，强烈推荐]，75-84填[匹配良好，推荐]，60-74填[基本匹配，可考虑]，40-59填[匹配度一般，需优化]，<40填[匹配度较低，不推荐]
- suggestions: {sug}

【最终输出格式】严格按以下JSON结构：
{{{{
  "jd_parsed": {{{{
    "job_title": "",
    "skill_requirements": [],
    "experience_requirements": "",
    "education_requirements": "",
    "project_requirements": ""
  }}}},
  "resume_parsed": {{{{
    "skills": [],
    "experience": "",
    "education": "",
    "projects": []
  }}}},
  "match_result": {{{{
    "matching_matrix": {{{{
      "skill_match": 0,
      "experience_match": 0,
      "education_match": 0,
      "project_match": 0
    }}}},
    "highlights": [],
    "summary": "",
    "suggestions": {{{{
      "skills": "",
      "experience": "",
      "projects": ""
    }}}}
  }}}}
}}}}

【JD内容】
{jd_text}

【简历内容】
{resume_text}"""

def _safe_json_parse(raw):
    """Parse JSON from LLM output, handling common issues."""
    raw = raw.strip()
    # Remove markdown code fences if present
    if raw.startswith("```"):
        lines = raw.split("\n")
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        raw = "\n".join(lines)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # Try to extract JSON object from text
        m = re.search(r"\{[\s\S]*\}", raw)
        if m:
            try:
                return json.loads(m.group())
            except json.JSONDecodeError:
                pass
        return None


# ==== MAIN ====

if __name__ == "__main__":
    init_db()
    host = os.environ.get("FLASK_HOST", "127.0.0.1")
    port = int(os.environ.get("FLASK_PORT", 5000))
    print("AI岗位匹配器启动中...")
    print(f"浏览器打开 http://{host}:{port} 即可使用")
    app.run(host=host, port=port, debug=False)
