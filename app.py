# -*- coding: utf-8 -*-
"""学习通可视化抓取工具 — Web 服务端（多账号版）。

启动：
    .venv/bin/python app.py
浏览器打开 http://127.0.0.1:8000

页面流程：登录（可登录多个账号）→ 选择「课程 / 作业 / 签到 / 考试」→
按当前账号精准抓取并即时展示；章节学习页可为任意账号启动学习任务，
多个账号的看课任务并行运行、独立日志与进度。

作业/签到/考试采用 SSE（Server-Sent Events）流式返回：每抓完一门课程
立刻推送到页面，无需等待全部课程抓取完成。
"""

import json
import queue
import threading
import time

import requests
from flask import Flask, Response, jsonify, request, send_from_directory

from chaoxing import parsers
from chaoxing.ai import AIAnswerer
from chaoxing.client import ChaoxingClient, ChaoxingError, LoginError
from chaoxing.signer import SignError, Signer
from chaoxing.study import StudyEngine, StudyError

app = Flask(__name__, static_folder="static", static_url_path="/static")
app.json.ensure_ascii = False

# 学习任务心跳间隔（秒）：周期性向前端推送当前位置快照
HEARTBEAT_SEC = 120

# 多账号状态：phone -> {client, courses, student, study}
_accounts = {}
# 前端当前操作的账号（查询/签到/学习配置默认对象）
_current_phone = ""


def _new_study():
    """单个账号的学习会话状态。"""
    return {
        "course": None, "knowledgeIds": [], "speed": 1.0,
        "doVideo": True, "doQuiz": False, "doDoc": True, "review": False,
        "answerer": None, "stop": False, "running": False,
    }


def _get_account(phone=""):
    """按手机号取账号；缺省取当前账号。返回账号 dict 或 None。"""
    if phone:
        return _accounts.get(str(phone))
    return _accounts.get(_current_phone)


def _require_account(phone=""):
    """取账号，失败返回 (None, 401 响应)。"""
    account = _get_account(phone)
    if account is None:
        return None, _not_logged_in()
    return account, None


def _accounts_brief():
    """账号列表摘要（供前端账号切换器）。"""
    return [{
        "phone": phone,
        "name": ((a.get("student") or {}).get("name")) or phone,
        "uid": (a.get("student") or {}).get("uid") or "",
        "current": phone == _current_phone,
    } for phone, a in _accounts.items()]


def _find_course(course_id, account):
    """按 courseId 在指定账号的课程缓存中查找课程。"""
    return next((c for c in (account.get("courses") or [])
                 if c["courseId"] == str(course_id)), None)


# ------------------------------------------------------------------ 工具

def _sse(payload):
    return "data: %s\n\n" % json.dumps(payload, ensure_ascii=False)


def _course_brief(course):
    return {
        "name": course.get("name") or "(未命名)",
        "courseId": course.get("courseId", ""),
        "clazzId": course.get("clazzId", ""),
        "teacher": course.get("teacher") or "-",
    }


def _not_logged_in():
    return jsonify({"ok": False, "message": "账号未登录或登录已失效"}), 401


def _arg_account():
    """从 query / JSON body 解析账号参数（可缺省 → 当前账号）。"""
    phone = (request.args.get("account") or "").strip()
    if not phone:
        payload = request.get_json(force=True, silent=True) or {}
        phone = str(payload.get("account") or "").strip()
    return phone


# ------------------------------------------------------------------ 页面

@app.route("/")
def index():
    return send_from_directory("static", "index.html")


# ------------------------------------------------------------------ 会话（多账号）

@app.route("/api/login", methods=["POST"])
def api_login():
    """登录账号：成功后加入账号列表（同手机号覆盖旧会话）。"""
    data = request.get_json(force=True, silent=True) or {}
    phone = (data.get("phone") or "").strip()
    password = data.get("password") or ""
    if not phone or not password:
        return jsonify({"ok": False, "message": "请输入账号和密码"}), 400

    client = ChaoxingClient(sleep=0.3, debug=True)
    try:
        scheme = client.login(phone, password)
    except LoginError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 401
    except (ChaoxingError, requests.RequestException) as exc:
        return jsonify({"ok": False, "message": "登录请求失败：%s" % exc}), 500

    # 登录后立即预取课程：「课程」页签秒开，其他页签也依赖课程列表
    try:
        courses = client.get_courses()
    except (ChaoxingError, requests.RequestException):
        courses = []
    student = client.get_user_info()
    # 同手机号重复登录：替换会话（沿用未完成的学习任务状态则无意义，重置）
    _accounts[str(phone)] = {
        "client": client, "courses": courses, "student": student,
        "study": _new_study(),
    }
    global _current_phone
    _current_phone = str(phone)
    return jsonify({
        "ok": True, "scheme": scheme, "student": student,
        "courses": courses,
        "accounts": _accounts_brief(),
        "current": _current_phone,
    })


@app.route("/api/status")
def api_status():
    return jsonify({
        "loggedIn": bool(_accounts),
        "accounts": _accounts_brief(),
        "current": _current_phone,
    })


@app.route("/api/account/switch", methods=["POST"])
def api_account_switch():
    """切换前端当前操作账号。"""
    phone = _arg_account()
    if phone not in _accounts:
        return jsonify({"ok": False, "message": "账号不存在"}), 404
    global _current_phone
    _current_phone = phone
    return jsonify({"ok": True, "accounts": _accounts_brief(),
                    "current": _current_phone})


@app.route("/api/logout", methods=["POST"])
def api_logout():
    """退出指定账号（缺省当前账号）；仍有其他账号时保持登录态。"""
    global _current_phone
    phone = _arg_account() or _current_phone
    if phone and phone in _accounts:
        _accounts.pop(phone, None)
    if _current_phone == phone:
        _current_phone = next(iter(_accounts), "")
    return jsonify({
        "ok": True, "accounts": _accounts_brief(),
        "current": _current_phone,
    })


# ------------------------------------------------------------------ 课程

@app.route("/api/courses")
def api_courses():
    account, err = _require_account(_arg_account())
    if err:
        return err
    try:
        account["courses"] = account["client"].get_courses()
    except (ChaoxingError, requests.RequestException) as exc:
        return jsonify({"ok": False, "message": "课程获取失败：%s" % exc}), 500
    return jsonify({"ok": True, "courses": account["courses"]})


# ------------------------------------------------------------------ 流式抓取（SSE）

def _stream(fetcher, keyword="", account=None):
    """通用 SSE 生成器：按课程名筛选后逐门课程调用 fetcher(client, course) → (rows, error)。"""
    client = account["client"]
    courses = account["courses"] or client.get_courses()
    account["courses"] = courses
    if keyword:
        courses = [c for c in courses if keyword in (c.get("name") or "")]

    def generate():
        yield _sse({"type": "meta", "total": len(courses),
                    "keyword": keyword})
        for index, course in enumerate(courses, 1):
            rows, error = [], ""
            try:
                rows, error = fetcher(client, course)
            except (ChaoxingError, requests.RequestException) as exc:
                error = "获取失败：%s" % exc
            yield _sse({"type": "course", "index": index,
                        "course": _course_brief(course),
                        "rows": rows, "error": error})
            time.sleep(client.sleep)
        yield _sse({"type": "done"})

    return Response(generate(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache",
                             "X-Accel-Buffering": "no"})


def _fetch_signs(client, course):
    """当前正在进行的签到（含签到类型）。"""
    return client.get_ongoing_signs(course["courseId"], course["clazzId"]), ""


def _fetch_course_signs(client, course):
    """按课程名搜索：该课程全部签到活动（含已结束），含人数详情。"""
    return client.get_course_signs(course["courseId"], course["clazzId"]), ""


def _fetch_homeworks(client, course):
    """待完成作业（状态含「未」）。"""
    homeworks, _, errors = client.get_course_tasks(
        course, want_work=True, want_exam=False)
    pending = [h for h in homeworks if "未" in (h.get("status") or "")]
    return pending, "; ".join(errors)


def _fetch_exams(client, course):
    """全部考试。"""
    _, exams, errors = client.get_course_tasks(
        course, want_work=False, want_exam=True)
    return exams, "; ".join(errors)


@app.route("/api/signs")
def api_signs():
    account, err = _require_account(_arg_account())
    if err:
        return err
    keyword = (request.args.get("keyword") or "").strip()
    if keyword:
        # 搜索模式：按课程名匹配，返回该课程全部签到活动（含已结束）
        return _stream(_fetch_course_signs, keyword, account)
    return _stream(_fetch_signs, account=account)


@app.route("/api/homeworks")
def api_homeworks():
    account, err = _require_account(_arg_account())
    if err:
        return err
    return _stream(_fetch_homeworks, account=account)


@app.route("/api/exams")
def api_exams():
    account, err = _require_account(_arg_account())
    if err:
        return err
    return _stream(_fetch_exams, account=account)


# ------------------------------------------------------------------ 远程签到

@app.route("/api/sign/options")
def api_sign_options():
    """签到活动详情：类型 / 手势码 / 位置要求 / 他人照片 / 二维码图片。"""
    account, err = _require_account(_arg_account())
    if err:
        return err
    active_id = request.args.get("activeId", "")
    course_id = request.args.get("courseId", "")
    class_id = request.args.get("classId", "")
    if not (active_id and course_id and class_id):
        return jsonify({"ok": False, "message": "缺少 activeId/courseId/classId"}), 400
    signer = Signer(account["client"])
    try:
        detail = signer.get_detail(active_id)
        sign_type = parsers.classify_sign_type(detail)
        photos = []
        qrcode = ""
        presign_html = ""
        if int(detail.get("ifphoto") or 0) == 1:
            # 拍照签到：抓取他人已提交的照片供复用（页面同时用于调试）
            try:
                photos = signer.get_activity_photos(course_id, class_id, active_id)
            except requests.RequestException:
                photos = []
        if sign_type == "二维码签到":
            # 预签到页面可能含二维码；同时尝试二维码图片接口
            try:
                presign_html = signer.pre_sign(course_id, class_id, active_id)
            except requests.RequestException:
                presign_html = ""
            qrcode = signer.get_qrcode_image(active_id)
        elif sign_type == "位置签到":
            _, lat0, lng0 = Signer.extract_location(detail)
            if not (lat0 and lng0):
                # 详情缺坐标：从预签到页面兜底提取
                try:
                    presign_html = signer.pre_sign(course_id, class_id, active_id)
                except requests.RequestException:
                    presign_html = ""
    except (SignError, requests.RequestException) as exc:
        return jsonify({"ok": False, "message": "签到详情获取失败：%s" % exc}), 500
    # 位置签到：多字段兼容提取（详情 + 预签到页兜底）
    location = None
    text, lat, lng = Signer.extract_location(detail)
    if not (lat and lng) and presign_html:
        text2, lat2, lng2 = _location_from_presign(presign_html)
        text = text or text2
        lat, lng = lat or lat2, lng or lng2
    if text or (lat and lng):
        location = {"text": text, "latitude": lat, "longitude": lng}
    return jsonify({
        "ok": True,
        "signType": sign_type,
        "signcode": str(detail.get("signcode") or ""),
        "location": location,
        "photos": photos,
        "qrcode": qrcode,
    })


def _location_from_presign(html):
    """从预签到页面提取教师指定位置（详情接口字段缺失时的兜底）。"""
    import re as _re
    text = lat = lng = ""
    m = _re.search(r'locationText["\']?\s*[:=]\s*["\']([^"\']+)', html)
    if m:
        text = m.group(1)
    m = _re.search(r'latitude["\']?\s*[:=]\s*["\']?(-?\d+\.?\d*)', html)
    if m:
        lat = m.group(1)
    m = _re.search(r'longitude["\']?\s*[:=]\s*["\']?(-?\d+\.?\d*)', html)
    if m:
        lng = m.group(1)
    return text, lat, lng


@app.route("/api/sign/upload", methods=["POST"])
def api_sign_upload():
    """上传签到照片，返回 objectId。"""
    account, err = _require_account(_arg_account())
    if err:
        return err
    photo = request.files.get("photo")
    if photo is None:
        return jsonify({"ok": False, "message": "未收到照片文件"}), 400
    signer = Signer(account["client"])
    try:
        object_id = signer.upload_photo(photo.read(),
                                        photo.filename or "photo.jpg")
    except (SignError, requests.RequestException) as exc:
        return jsonify({"ok": False, "message": "照片上传失败：%s" % exc}), 500
    return jsonify({"ok": True, "objectId": object_id})


@app.route("/api/sign/do", methods=["POST"])
def api_sign_do():
    """执行远程签到（预签到 + 提交）。"""
    account, err = _require_account(_arg_account())
    if err:
        return err
    payload = request.get_json(force=True, silent=True) or {}
    active_id = str(payload.get("activeId") or "")
    course_id = str(payload.get("courseId") or "")
    class_id = str(payload.get("classId") or "")
    if not (active_id and course_id and class_id):
        return jsonify({"ok": False, "message": "缺少 activeId/courseId/classId"}), 400
    name = str(payload.get("name") or
               (account.get("student") or {}).get("name") or "")
    object_id = str(payload.get("objectId") or "")
    address = str(payload.get("address") or "")
    latitude = str(payload.get("latitude") or "")
    longitude = str(payload.get("longitude") or "")
    signer = Signer(account["client"])
    try:
        signer.pre_sign(course_id, class_id, active_id)
        ok, message = signer.do_sign(active_id, name=name, object_id=object_id,
                                     address=address, latitude=latitude,
                                     longitude=longitude)
    except (SignError, requests.RequestException) as exc:
        return jsonify({"ok": False, "message": "签到请求失败：%s" % exc}), 500
    return jsonify({"ok": ok, "message": message})


# ------------------------------------------------------------------ 章节自动化学习（每账号独立任务）

@app.route("/api/study/chapters")
def api_study_chapters():
    """获取指定账号、指定课程的章节树。"""
    account, err = _require_account(_arg_account())
    if err:
        return err
    course = _find_course(request.args.get("courseId", ""), account)
    if course is None:
        return jsonify({"ok": False, "message": "课程不存在，请刷新课程列表"}), 404
    try:
        chapters = StudyEngine(account["client"]).get_chapters(course)
    except (StudyError, requests.RequestException) as exc:
        return jsonify({"ok": False, "message": "章节获取失败：%s" % exc}), 500
    return jsonify({"ok": True, "chapters": chapters})


@app.route("/api/study/prepare", methods=["POST"])
def api_study_prepare():
    """保存指定账号的自动化配置（课程/章节/倍速/AI）。"""
    account, err = _require_account(_arg_account())
    if err:
        return err
    study = account["study"]
    if study["running"]:
        return jsonify({"ok": False, "message": "该账号已有学习任务进行中"}), 409
    payload = request.get_json(force=True, silent=True) or {}
    course = _find_course(payload.get("courseId", ""), account)
    if course is None:
        return jsonify({"ok": False, "message": "课程不存在，请刷新课程列表"}), 404
    knowledge_ids = [str(k) for k in payload.get("knowledgeIds") or []]
    if not knowledge_ids:
        return jsonify({"ok": False, "message": "请至少选择一个章节"}), 400
    try:
        speed = min(max(float(payload.get("speed") or 1.0), 0.1), 16.0)
    except (TypeError, ValueError):
        speed = 1.0
    ai = payload.get("ai") or {}
    answerer = None
    if ai.get("apiKey"):
        answerer = AIAnswerer(
            base_url=ai.get("baseUrl") or "https://api.openai.com/v1",
            api_key=ai["apiKey"],
            model=ai.get("model") or "gpt-4o-mini",
        )
    study.update({
        "course": course,
        "knowledgeIds": knowledge_ids,
        "speed": speed,
        "doVideo": bool(payload.get("doVideo", True)),
        "doQuiz": bool(payload.get("doQuiz", False)),
        "doDoc": bool(payload.get("doDoc", True)),
        "review": bool(payload.get("review", False)),
        "answerer": answerer,
        "stop": False,
    })
    result = {"ok": True}
    if study["doQuiz"] and answerer is None:
        result["warning"] = "勾选了测验但未配置 AI，测验将被跳过"
    return jsonify(result)


@app.route("/api/study/run")
def api_study_run():
    """SSE 流式执行指定账号的章节自动化学习（每账号独立线程，可并行）。"""
    account, err = _require_account(_arg_account())
    if err:
        return err
    study = account["study"]
    if study.get("course") is None:
        return _not_logged_in()
    if study["running"]:
        return jsonify({"ok": False, "message": "该账号已有学习任务进行中"}), 409
    if not study["doVideo"] and not study["doQuiz"] and not study["doDoc"]:
        return jsonify({"ok": False, "message": "请至少选择一种任务类型"}), 400
    client = account["client"]
    course = study["course"]

    def generate():
        study["running"] = True
        study["stop"] = False
        events = queue.Queue()
        pos = {}          # 当前位置快照（章节/任务/进度）
        started_at = time.time()

        def track(event):
            """事件入队前维护位置快照，供心跳推送。"""
            etype = event.get("type")
            if etype == "chapter_start":
                pos["chapter"] = event.get("name")
                pos.update(task=None, taskType=None, played=0, duration=0)
            elif etype == "video_start":
                pos.update(task=event.get("name"), taskType="video",
                           played=0, duration=0)
            elif etype == "video_progress":
                pos.update(task=event.get("name"), taskType="video",
                           played=event.get("played", 0),
                           duration=event.get("duration", 0))
            elif etype == "doc_start":
                pos.update(task=event.get("name"), taskType="doc",
                           played=0, duration=0)
            elif etype == "doc_progress":
                pos.update(task=event.get("name"), taskType="doc",
                           played=event.get("page", 0),
                           duration=event.get("total", 0))
            elif etype == "quiz_start":
                pos.update(task=event.get("name"), taskType="quiz",
                           played=0, duration=0)
            if "stats" in event:
                pos["stats"] = event["stats"]
            events.put(event)

        def worker():
            engine = StudyEngine(client, on_event=track)
            try:
                engine.run(
                    course,
                    study["knowledgeIds"],
                    speed=study["speed"],
                    do_video=study["doVideo"],
                    do_quiz=study["doQuiz"],
                    do_doc=study["doDoc"],
                    review=study["review"],
                    ai_answerer=study["answerer"],
                    stop_check=lambda: study["stop"],
                )
            except Exception as exc:  # 兜底：任何异常都推送给前端
                events.put({"type": "fatal", "message": "任务异常终止：%s" % exc})
            finally:
                events.put(None)  # 结束标记

        threading.Thread(target=worker, daemon=True).start()
        last_beat = time.time()
        try:
            while True:
                # 心跳：无论事件是否在流动，每 HEARTBEAT_SEC 推一次位置快照
                if time.time() - last_beat >= HEARTBEAT_SEC:
                    yield _sse({"type": "heartbeat", "pos": dict(pos),
                                "elapsed": int(time.time() - started_at)})
                    last_beat = time.time()
                try:
                    event = events.get(timeout=2)
                except queue.Empty:
                    continue
                if event is None:
                    break
                yield _sse(event)
        finally:
            study["running"] = False

    return Response(generate(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache",
                             "X-Accel-Buffering": "no"})


@app.route("/api/study/stop", methods=["POST"])
def api_study_stop():
    """请求停止指定账号的学习任务（等待当前任务点结束后生效）。"""
    account, err = _require_account(_arg_account())
    if err:
        return err
    account["study"]["stop"] = True
    return jsonify({"ok": True})


@app.route("/api/study/sessions")
def api_study_sessions():
    """各账号学习任务的运行状态（供前端恢复/概览）。"""
    sessions = []
    for phone, account in _accounts.items():
        study = account["study"]
        if study.get("course") is not None:
            sessions.append({
                "account": phone,
                "name": ((account.get("student") or {}).get("name")) or phone,
                "running": study["running"],
                "course": _course_brief(study["course"]),
                "speed": study["speed"],
            })
    return jsonify({"ok": True, "sessions": sessions})


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8000, threaded=True)
