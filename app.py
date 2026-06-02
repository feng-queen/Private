import hashlib
import json
import os
import re
import sqlite3
import time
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
DEEPSEEK_MODEL = "deepseek-chat"

# In-memory match result cache: hash → (jd_obj, resume_obj, match_obj)
_match_cache = {}


SENSITIVE_PATTERNS = [
    r"习近平", r"习近平", r"李克强", r"政治敏感", r"台独", r"藏独", r"疆独",
    r"法轮功", r"六四", r"色情", r"赌博", r"毒品", r"枪支",
    r"暴恐", r"颠覆国家", r"分裂国家",
]


def get_db():
    os.makedirs(DB_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db():
    # Retry up to 10 times to handle concurrent worker startup
    for attempt in range(10):
        try:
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
            # Add jd_data / resume_data columns for existing databases
            for col in ("jd_data", "resume_data"):
                try:
                    conn.execute(f"ALTER TABLE match_history ADD COLUMN {col} TEXT")
                except sqlite3.OperationalError:
                    pass  # column already exists
            conn.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('active_matches', '0')")
            conn.commit()
            conn.close()
            return
        except sqlite3.OperationalError:
            time.sleep(1)
    # Final attempt — let it raise if still failing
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
    for col in ("jd_data", "resume_data"):
        try:
            conn.execute(f"ALTER TABLE match_history ADD COLUMN {col} TEXT")
        except sqlite3.OperationalError:
            pass
    conn.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('active_matches', '0')")
    conn.commit()
    conn.close()


def get_config(key):
    # Check environment variable first (for production deployments)
    env_map = {"api_key": "DEEPSEEK_API_KEY"}
    if key in env_map:
        env_val = os.environ.get(env_map[key])
        if env_val:
            return env_val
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
    return OpenAI(api_key=api_key, base_url=DEEPSEEK_BASE_URL, timeout=60.0, max_retries=0)


def _clean_text(text):
    """Remove invisible/format characters and normalize whitespace."""
    import unicodedata
    # Filter out format chars (zero-width, BOM, bidi marks etc.) but keep newlines/tabs
    cleaned = "".join(
        ch for ch in text
        if unicodedata.category(ch) not in ("Cf", "Cc", "Co", "Cs")
        or ch in ("\n", "\t", "\r")
    )
    cleaned = re.sub(r"\n{4,}", "\n\n\n", cleaned)
    cleaned = re.sub(r"[ \t]{3,}", "  ", cleaned)
    return cleaned.strip()


def _has_meaningful_content(text):
    """Check if text has meaningful content (not just garbage/symbols)."""
    cjk = len(re.findall(r"[一-鿿]", text))
    words = len(re.findall(r"[a-zA-Z]+", text))
    meaningful = cjk + words * 2
    total = len(text.strip())
    if total > 100 and meaningful < total * 0.1:
        return False
    if total > 50 and meaningful < 5:
        return False
    return True


def check_sensitive(text):
    for pattern in SENSITIVE_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE):
            return True
    return False


MAX_CONCURRENT = 2

# ==== LOCAL PARSERS (Layer 1: fast, no API cost) ====

SKILL_KEYWORDS = [
    # 编程语言
    "Python", "Java", "JavaScript", "TypeScript", "C", "C++", "C#", "Go", "Rust", "Ruby",
    "PHP", "Swift", "Kotlin", "Scala", "R", "MATLAB", "Dart", "Perl", "Lua",
    "Shell", "Bash", "PowerShell", "SQL", "PL/SQL",
    # Web
    "HTML", "CSS", "React", "Vue", "Angular", "Node.js", "Express", "Django",
    "Flask", "Spring", "Spring Boot", "Spring Cloud", "MyBatis", "Hibernate",
    "jQuery", "Bootstrap", "Webpack", "Vite", "Next.js", "Nuxt", "GraphQL",
    "REST API", "WebSocket", "Nginx", "Apache", "Tomcat",
    # 移动端
    "iOS", "Android", "Flutter", "React Native", "uniapp", "SwiftUI",
    # 数据库
    "MySQL", "PostgreSQL", "MongoDB", "Redis", "Elasticsearch", "Oracle",
    "SQLite", "SQL Server", "ClickHouse", "HBase", "Hive", "Cassandra",
    "Neo4j", "DynamoDB", "TiDB",
    # 云原生 & DevOps
    "AWS", "Azure", "GCP", "Docker", "Kubernetes", "Jenkins", "CI/CD",
    "Git", "GitLab", "GitHub", "Terraform", "Ansible", "Prometheus",
    "Grafana", "ELK", "Kafka", "RabbitMQ", "RocketMQ", "Zookeeper",
    "Linux", "Unix", "CentOS", "Ubuntu",
    # AI / 机器学习
    "机器学习", "深度学习", "自然语言处理", "计算机视觉", "TensorFlow", "PyTorch",
    "Scikit-learn", "Pandas", "NumPy", "LLM", "大模型", "NLP", "CV", "OCR",
    "Transformers", "LangChain", "向量数据库", "RAG", "AIGC",
    # 大数据
    "Hadoop", "Spark", "Flink", "Hive", "数据仓库", "数据湖", "ETL",
    "数据分析", "数据挖掘", "数据建模", "BI", "Tableau", "Power BI",
    # 架构 & 系统设计
    "微服务", "分布式", "高并发", "性能优化", "系统设计", "架构设计",
    "领域驱动设计", "DDD", "设计模式", "重构",
    # 项目管理 & 方法论
    "项目管理", "敏捷开发", "Scrum", "Kanban", "需求分析", "团队管理",
    # 设计
    "Figma", "Sketch", "Photoshop", "Illustrator", "UI设计", "UX设计",
    "交互设计", "视觉设计", "AE", "Premiere", "Blender",
    # 运营 & 市场
    "新媒体运营", "短视频", "内容运营", "用户增长", "品牌策划", "市场调研",
    "SEO", "SEM", "社群运营", "私域", "直播",
    # 办公 & 通用
    "Excel", "PPT", "Word", "办公软件", "数据分析",
    # 语言能力
    "英语", "日语", "韩语", "法语", "德语", "西班牙语",
    # 软技能
    "沟通能力", "团队协作", "领导力", "执行力", "抗压能力", "学习能力",
    "问题解决", "逻辑思维", "创新",
]

# Degree patterns for education extraction
DEGREE_PATTERNS = [
    r"博士", r"硕士", r"MBA", r"EMBA", r"研究生",
    r"本科", r"学士", r"大专", r"专科", r"高中", r"中专",
]


def _extract_skills(text):
    """Extract skills from text by keyword matching."""
    found = []
    text_lower = text.lower()
    for skill in SKILL_KEYWORDS:
        slow = skill.lower()
        # Use word boundary check to avoid substring false matches (e.g. "R" in "React")
        if len(skill) == 1:
            # Single-char skills: must be standalone word
            if re.search(rf"\b{re.escape(slow)}\b", text_lower):
                found.append(skill)
        else:
            if slow in text_lower:
                found.append(skill)
    # Also match "熟悉/精通/掌握 XXX" patterns for Chinese context
    skill_ctx = re.findall(
        r"(?:熟悉|精通|掌握|熟练|了解|使用过|擅长|运用)(?:了|过)?([一-鿿\w+#.\-]{2,20}?)(?:[,，、。；;]|\s{2,}|$|\n)",
        text,
    )
    for m in skill_ctx:
        m = m.strip()
        if len(m) >= 2 and m not in found:
            found.append(m)
    return list(dict.fromkeys(found))  # dedup keeping order


def _extract_projects(text):
    """Extract project entries from resume text."""
    projects = []
    # Pattern: project section headers
    proj_section = re.split(r"(?:项目经验|项目经历|主要项目|参与项目|负责项目)", text)
    if len(proj_section) > 1:
        # Take content after the project section header
        proj_text = "\n".join(proj_section[1:])
        # Split into individual projects
        proj_items = re.split(r"\n(?=[•\-·\d]+[\.\、\)])", proj_text)
        for item in proj_items[:5]:
            item = item.strip()
            if len(item) > 10:
                projects.append(item[:120])
    # Fallback: look for lines with project-related patterns
    if not projects:
        for line in text.split("\n"):
            line = line.strip()
            if re.search(r"(?:项目|产品)[：:\s].{5,}", line):
                projects.append(line[:120])
    return projects[:3]


def _parse_jd_local(text):
    """Parse JD text locally — extract structured info with regex/heuristics."""
    lines = [l.strip() for l in text.split("\n") if l.strip()]

    # 1. Job title
    job_title = "未知岗位"
    title_pats = [
        r"(?:岗位|职位|招聘)[：:\s]*(.{2,50})",
        r"^(.{2,30}?(?:工程师|经理|专员|主管|总监|设计师|运营|开发|测试|产品|架构|前端|后端|全栈|数据|算法|运维|安全|销售|市场|财务|人事|行政|客服|实习|助理|顾问|代表|编辑|讲师|教师|研究员|科学家))",
    ]
    for line in lines[:6]:
        for pat in title_pats:
            m = re.search(pat, line)
            if m:
                t = m.group(1).strip()
                if 2 <= len(t) <= 50 and not t.startswith(("【", "（")):
                    job_title = t
                    break
        if job_title != "未知岗位":
            break
    # If not found, use first meaningful line
    if job_title == "未知岗位" and lines:
        first = lines[0]
        if not re.search(r"[【\[\(（]", first) and len(first) <= 60:
            job_title = first

    # 2. Skills
    skill_requirements = _extract_skills(text)
    if not skill_requirements:
        skill_requirements = ["详见JD"]

    # 3. Experience requirements
    experience_requirements = "详见JD"
    exp_pats = [
        r"(\d+[-\s]*\d*[-\s]*年[^\n。，]{0,80}经验[^\n。，]*)",
        r"(?:经验|年限|工作年限)[：:]\s*(.{2,100}?)(?:。|\n|$)",
        r"(?:具有|拥有|具备)(\d+[-\s]*\d*[-\s]*年[^\n。，]{0,30})",
    ]
    for pat in exp_pats:
        m = re.search(pat, text)
        if m:
            experience_requirements = m.group(0).strip()[:120]
            break

    # 4. Education requirements
    education_requirements = "详见JD"
    edu_pats = [
        r"(?:学历|教育|学位)[：:]\s*(.{2,100}?)(?:。|\n|$)",
        r"(本科|硕士|博士|大专|研究生|MBA|EMBA)(?:及以上|及以上学历|学历|以上学历|以上|毕业)?",
    ]
    for pat in edu_pats:
        m = re.search(pat, text)
        if m:
            education_requirements = m.group(0).strip()[:100]
            break

    # 5. Project requirements
    project_requirements = "[不限]"
    proj_pats = [
        r"(?:项目|产品)(?:经验|要求)[：:]\s*(.{2,100}?)(?:。|\n|$)",
        r"(?:负责|参与|主导)(?:过|了)(.{2,60}?)(?:项目|产品|系统|平台)",
    ]
    for pat in proj_pats:
        m = re.search(pat, text)
        if m:
            project_requirements = m.group(0).strip()[:100]
            break

    return {
        "job_title": job_title[:50],
        "skill_requirements": skill_requirements[:8],
        "experience_requirements": experience_requirements,
        "education_requirements": education_requirements,
        "project_requirements": project_requirements,
    }


def _parse_resume_local(text):
    """Parse resume text locally — extract structured info with regex/heuristics."""

    # 1. Skills
    skills = _extract_skills(text)
    if not skills:
        skills = ["详见简历"]

    # 2. Experience summary
    experience = "详见简历"
    exp_pats = [
        r"(?:工作|职业|从业)(?:经验|经历|背景)[：:]\s*(.{2,150}?)(?:。|\n|$)",
        r"(\d+[-\s]*年[^\n。，]{0,80}经验[^\n。，]*)",
        r"(?:具有|拥有|具备)(\d+[-\s]*年[^\n。，]{0,50})",
    ]
    for pat in exp_pats:
        m = re.search(pat, text)
        if m:
            experience = m.group(0).strip()[:150]
            break
    # If still not found, try to infer from date ranges
    if experience == "详见简历":
        date_ranges = re.findall(
            r"(\d{4}[\./\-年]\d{1,2})\s*[-\–至]\s*(\d{4}[\./\-年]\d{1,2}|至今|现在)",
            text,
        )
        if date_ranges:
            experience = f"工作经历涵盖 {len(date_ranges)} 段，详见简历"

    # 3. Education
    education = "详见简历"
    # School + major + degree
    uni_pat = r"([^\s，。,\.\n]{2,20}(?:大学|学院|University|College|Institute)[^\s，。,\.\n]*)"
    uni_m = re.search(uni_pat, text, re.IGNORECASE)
    degree_m = re.search("|".join(DEGREE_PATTERNS), text)
    major_pat = r"(?:专业|主修|方向)[：:]\s*(.{2,50}?)(?:。|\n|,|，|$)"
    major_m = re.search(major_pat, text)

    parts = []
    if uni_m:
        parts.append(uni_m.group(1))
    if major_m:
        parts.append(major_m.group(1).strip())
    if degree_m:
        parts.append(degree_m.group(0))
    if parts:
        education = " · ".join(parts)
    elif degree_m:
        education = degree_m.group(0)

    # 4. Projects
    projects = _extract_projects(text)

    return {
        "skills": skills[:8],
        "experience": experience,
        "education": education,
        "projects": projects,
    }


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
    content = resp.choices[0].message.content
    if not content:
        raise ValueError("LLM returned empty response")
    content = content.strip()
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

        jd_text = _clean_text((data.get("jd_text") or ""))
        resume_text = _clean_text((data.get("resume_text") or ""))
        mode = data.get("mode", "job_seeker")

        # --- validation ---
        if not jd_text:
            return jsonify({"error": "请填写完整岗位内容后再提交"}), 400
        if len(jd_text) < 200:
            return jsonify({"error": "JD内容过短，请补充完整岗位职责与要求"}), 400
        if len(jd_text) > 3000:
            return jsonify({"error": "JD内容过长，请精简至3000字以内"}), 400

        if not resume_text:
            return jsonify({"error": "请填写完整简历内容后再提交"}), 400
        if len(resume_text) < 200:
            return jsonify({"error": "简历内容过短，请补充完整经历信息"}), 400
        if len(resume_text) > 5000:
            return jsonify({"error": "简历内容过长，请精简至5000字以内"}), 400

        if check_sensitive(jd_text) or check_sensitive(resume_text):
            return jsonify({"error": "内容包含违规信息，请重新输入"}), 400

        if not _has_meaningful_content(jd_text):
            return jsonify({"error": "JD内容无效，请填写正规文字信息"}), 400
        if not _has_meaningful_content(resume_text):
            return jsonify({"error": "简历内容无效，请填写正规文字信息"}), 400

        # --- Queue check ---
        if not _acquire_slot():
            return jsonify({"queued": True, "message": "当前使用人数较多，已为您排队等候，请耐心等待～"})

        try:
            # --- Check cache ---
            cache_key = hashlib.md5((jd_text + "|||" + resume_text + "|||" + mode).encode("utf-8")).hexdigest()
            cached = _match_cache.get(cache_key)
            if cached:
                return jsonify(cached)

            # --- Layer 1: Local parsing (fast, no API cost) ---
            jd_obj = _parse_jd_local(jd_text)
            resume_obj = _parse_resume_local(resume_text)

            # --- Layer 2: Cloud matching (compact prompt, structured data only) ---
            raw = call_deepseek(
                "你是一位资深招聘评估专家。严格按JSON格式输出，不要输出任何其他内容。",
                _build_match_prompt(jd_obj, resume_obj, mode),
                max_tokens=1024,
                temperature=0,
                seed=42,
            )
            match_obj = _safe_json_parse(raw)
            # Handle model returning old full format (with jd_parsed/resume_parsed wrappers)
            if match_obj and "match_result" in match_obj and isinstance(match_obj.get("match_result"), dict):
                match_obj = match_obj["match_result"]
            if not match_obj or "matching_matrix" not in match_obj:
                print(f"[ERROR] LLM raw ({len(raw)} chars): {raw[:500]}", flush=True)
                # Auto-retry once with stricter instructions
                raw = call_deepseek(
                    "你是一个JSON输出机器人。只输出一行合法JSON，不要markdown，不要任何文字说明。否则系统将崩溃。",
                    _build_match_prompt(jd_obj, resume_obj, mode) + "\n\n【重要】只输出一行纯JSON，不要```json```代码块，不要任何解释文字。",
                    max_tokens=1024,
                    temperature=0,
                    seed=42,
                )
                match_obj = _safe_json_parse(raw)
                if match_obj and "match_result" in match_obj and isinstance(match_obj.get("match_result"), dict):
                    match_obj = match_obj["match_result"]
            if not match_obj or "matching_matrix" not in match_obj:
                print(f"[ERROR] Retry also failed. Raw ({len(raw)} chars): {raw[:500]}", flush=True)
                return jsonify({"error": "AI返回格式异常，请稍后重试"}), 500

            # Validate and compute total_score
            mm = match_obj.get("matching_matrix", {})
            scores = [
                mm.get("skill_match", 0),
                mm.get("experience_match", 0),
                mm.get("education_match", 0),
                mm.get("project_match", 0),
            ]
            match_obj["matching_matrix"]["total_score"] = round(sum(scores) / 4, 1)

            # --- Save history ---
            job_title = jd_obj.get("job_title", "未知岗位")
            total_score = match_obj["matching_matrix"]["total_score"]
            try:
                conn = get_db()
                conn.execute(
                    "INSERT INTO match_history (mode, job_title, total_score, match_data, jd_data, resume_data) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (mode, job_title, total_score,
                     json.dumps(match_obj, ensure_ascii=False),
                     json.dumps(jd_obj, ensure_ascii=False),
                     json.dumps(resume_obj, ensure_ascii=False)),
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
        app.logger.error(f"Match ValueError: {e}")
        msg = str(e)
        if "API Key" in msg:
            return jsonify({"error": "请先配置 DeepSeek API Key"}), 401
        return jsonify({"error": "AI 服务临时繁忙，稍候重试即可"}), 500
    except Exception as e:
        app.logger.error(f"Match exception: {type(e).__name__}: {e}")
        return jsonify({"error": "网络异常，请检查网络后重新尝试"}), 500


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
    d["jd_data"] = json.loads(d["jd_data"]) if d.get("jd_data") else None
    d["resume_data"] = json.loads(d["resume_data"]) if d.get("resume_data") else None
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


def _build_match_prompt(jd, resume, mode):
    """Build a compact matching-only prompt using pre-parsed structured data (Layer 2)."""
    sug = ""
    if mode == "hr":
        sug = "HR模式不生成建议，suggestions所有字段填空字符串"
    else:
        sug = "仅得分<70维度给1条建议，>=70填[无需优化]；全>=70则skills填[各维度匹配良好]"

    return f"""根据以下结构化信息进行四维匹配打分。只输出一行合法JSON，不要markdown代码块，不要任何解释文字。

【岗位要求】
职位：{jd.get('job_title', '')}
技能要求：{', '.join(jd.get('skill_requirements', []))}
经验要求：{jd.get('experience_requirements', '')}
学历要求：{jd.get('education_requirements', '')}
项目要求：{jd.get('project_requirements', '')}

【候选人】
技能：{', '.join(resume.get('skills', []))}
经验：{resume.get('experience', '')}
学历：{resume.get('education', '')}
项目：{json.dumps(resume.get('projects', []), ensure_ascii=False)}

【打分规则】0-100整数，按候选人能力与岗位要求的覆盖率评定：
- skill_match：技能覆盖比例
- experience_match：经验年限和行业对口
- education_match：学历专业符合度
- project_match：项目相关度
90-100高度匹配 / 75-89良好 / 60-74基本 / 40-59一般 / <40低

【必须输出】highlights(2-3条亮点，无则填["匹配度一般"])，summary(>=85强烈推荐/75-84推荐/60-74可考虑/40-59一般/<40不推荐)，suggestions({sug})

输出示例：
{{"matching_matrix":{{"skill_match":85,"experience_match":80,"education_match":90,"project_match":75}},"highlights":["技能高度匹配","项目经验丰富"],"summary":"匹配良好，推荐","suggestions":{{"skills":"[无需优化]","experience":"可补充管理经验","projects":"[无需优化]"}}}}"""

def _safe_json_parse(raw):
    """Robust JSON extraction from LLM output — handles all common quirks."""
    if not raw or not raw.strip():
        return None
    text = raw.strip()

    # 1) Direct parse
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # 2) Strip code fences (```json / ```)
    cleaned = text
    cleaned = re.sub(r"```(?:json)?\s*\n?", "", cleaned)
    cleaned = re.sub(r"\n?```", "", cleaned)
    cleaned = cleaned.strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # 3) Bracket-balanced extraction (handles extra text, {} and [] objects)
    openers = [("{", "}"), ("[", "]")]
    for open_ch, close_ch in openers:
        start = cleaned.find(open_ch)
        if start == -1:
            continue
        depth = 0
        in_str = False
        esc = False
        for i, ch in enumerate(cleaned[start:], start):
            if esc:
                esc = False
                continue
            if ch == "\\" and in_str:
                esc = True
                continue
            if ch == '"':
                in_str = not in_str
                continue
            if in_str:
                continue
            if ch in "{[":
                depth += 1
            elif ch in "}]":
                depth -= 1
                if depth == 0:
                    extracted = cleaned[start:i + 1]
                    # Try direct parse
                    try:
                        return json.loads(extracted)
                    except json.JSONDecodeError:
                        pass
                    # Fix trailing commas
                    fixed = re.sub(r",\s*}", "}", extracted)
                    fixed = re.sub(r",\s*]", "]", fixed)
                    try:
                        return json.loads(fixed)
                    except json.JSONDecodeError:
                        pass
                    # Fix double-braces (model mirrors {{ }} from prompt)
                    fixed = re.sub(r"\{\{", "{", fixed)
                    fixed = re.sub(r"\}\}", "}", fixed)
                    try:
                        return json.loads(fixed)
                    except json.JSONDecodeError:
                        pass
                    return None
    return None


# ==== MAIN ====

init_db()

if __name__ == "__main__":
    host = os.environ.get("FLASK_HOST", "127.0.0.1")
    port = int(os.environ.get("FLASK_PORT", 5000))
    print("AI岗位匹配器启动中...")
    print(f"浏览器打开 http://{host}:{port} 即可使用")
    app.run(host=host, port=port, debug=False)
