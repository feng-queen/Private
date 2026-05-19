# AI岗位匹配器 — API接口文档 v1.0

Base URL: `http://localhost:5000`

## 1. 配置

### GET /api/config
查询 API Key 配置状态。

**响应：**
```json
{"has_api_key": true}
```

### POST /api/config
保存 API Key。

**请求：**
```json
{"api_key": "sk-xxx"}
```
**响应：**
```json
{"success": true}
```

## 2. 匹配

### POST /api/match
执行完整匹配流程（JD解析 + 简历解析 + 四维匹配）。

**请求：**
```json
{
  "jd_text": "岗位描述文本...",
  "resume_text": "简历文本...",
  "mode": "job_seeker"
}
```
mode 取值：`hr` 或 `job_seeker`

**成功响应：**
```json
{
  "jd_parsed": {
    "job_title": "AI产品经理",
    "skill_requirements": ["Axure", "PRD撰写", ...],
    "experience_requirements": "3年以上...",
    "education_requirements": "本科及以上...",
    "project_requirements": "有0到1落地经验"
  },
  "resume_parsed": {
    "skills": ["Python", "Axure", ...],
    "experience": "2段实习...",
    "education": "湘潭大学 计算机...",
    "projects": ["国家级大创...", "校园..."]
  },
  "match_result": {
    "matching_matrix": {
      "skill_match": 85,
      "experience_match": 72,
      "education_match": 88,
      "project_match": 79,
      "total_score": 81.0
    },
    "highlights": ["亮点1", "亮点2", "亮点3"],
    "summary": "候选人与AI产品经理岗位匹配良好...",
    "suggestions": {
      "skills": "补充Prompt工程相关实践...",
      "experience": "积累AI产品实习...",
      "projects": "新增AI-Agent相关Demo..."
    }
  }
}
```

**错误响应：**
```json
{"error": "错误描述"}
```
HTTP 状态码：400(输入校验) / 401(未配置Key) / 500(服务异常)

## 3. 历史记录

### GET /api/history
获取匹配历史列表。

**响应：**
```json
[
  {
    "id": 1,
    "created_at": "2026-05-19 14:00:00",
    "mode": "job_seeker",
    "job_title": "AI产品经理",
    "total_score": 81.0
  }
]
```

### GET /api/history/<id>
获取某条历史记录的完整匹配结果。

### DELETE /api/history
清空全部历史记录。
