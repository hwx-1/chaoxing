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
import os
import queue
import threading
import time

import requests
from flask import Flask, Response, jsonify, request, send_from_directory

from chaoxing import parsers
from chaoxing.ai import AIAnswerer
from chaoxing.ai_models import OpenAICompatibleModel
from chaoxing.answering import AnswerDecisionEngine
from chaoxing.assessment_executors import AssessmentExecutors
from chaoxing.assessment import AssessmentError, validate_assessment_url
from chaoxing.client import ChaoxingClient, ChaoxingError, LoginError
from chaoxing.foundation import ApplicationRuntime
from chaoxing.notifications import (
    Notification, NotificationError, NotificationService, WxPusherClient,
)
from chaoxing.orders import (
    InvalidTransition, OrderError, OrderItemSpec, OrderStatus,
)
from chaoxing.query_executors import QueryExecutors
from chaoxing.redaction import stable_hash
from chaoxing.secrets import CredentialError, build_credential_store
from chaoxing.signer import CaptchaRequired, SignError, Signer
from chaoxing.sign_executors import SignExecutors
from chaoxing.study import StudyEngine, StudyError
from chaoxing.study_executors import StudyExecutors
from chaoxing.storage import SCHEMA_VERSION
from chaoxing.worker import OrderWorker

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
        "id": a.get("accountId") or "",
        "current": phone == _current_phone,
    } for phone, a in _accounts.items()]


def _find_course(course_id, account):
    """按 courseId 在指定账号的课程缓存中查找课程。"""
    return next((c for c in (account.get("courses") or [])
                 if c["courseId"] == str(course_id)), None)


def _foundation():
    """Lazily initialize persistent infrastructure.

    Tests and future desktop composition can inject an isolated runtime through
    ``app.extensions['xxt_runtime']`` before the first v2 request.
    """
    runtime = app.extensions.get("xxt_runtime")
    if runtime is None:
        runtime = ApplicationRuntime.create()
        app.extensions["xxt_runtime"] = runtime
    if app.extensions.get("xxt_executors_runtime") is not runtime:
        QueryExecutors(_account_by_id).register(runtime.executors)
        SignExecutors(_account_by_id).register(runtime.executors)
        StudyExecutors(_account_by_id).register(runtime.executors)
        AssessmentExecutors(_account_by_id, _answer_engine).register(runtime.executors)
        runtime.workers.on_result = _send_order_notification
        app.extensions["xxt_executors_runtime"] = runtime
    if app.config.get("XXT_BACKGROUND_WORKERS") and not runtime.workers.running:
        runtime.workers.start()
    return runtime


def _account_by_id(account_id):
    return next((account for account in _accounts.values()
                 if account.get("accountId") == account_id), None)


def _persistent_account_id(phone, account):
    account_id = account.get("accountId")
    if not account_id:
        account_id = stable_hash("chaoxing-account:%s" % phone)[:32]
        account["accountId"] = account_id
    student = account.get("student") or {}
    _foundation().database.upsert_account(
        account_id, phone, student.get("name") or "", student.get("uid") or "")
    return account_id


def _credential_store():
    store = app.extensions.get("xxt_credential_store")
    if store is None:
        store = build_credential_store(
            _foundation().config.paths.secrets,
            os.environ.get("XXT_MASTER_PASSWORD") or "")
        app.extensions["xxt_credential_store"] = store
    return store


def _wxpusher_key(account_id):
    return "wxpusher:%s" % account_id


def _wxpusher_config(account_id):
    try:
        return _credential_store().get(_wxpusher_key(account_id)) or {}
    except CredentialError:
        return {}


def _ai_models_key(account_id):
    return "ai-models:%s" % account_id


def _ai_models_config(account_id):
    try:
        return _credential_store().get(_ai_models_key(account_id)) or {}
    except CredentialError:
        return {}


def _answer_engine(account_id):
    config = _ai_models_config(account_id)
    primary = config.get("primary") or {}
    reviewer = config.get("reviewer") or {}
    if not all((primary.get("baseUrl"), primary.get("apiKey"), primary.get("model"),
                reviewer.get("baseUrl"), reviewer.get("apiKey"), reviewer.get("model"))):
        return None
    try:
        return AnswerDecisionEngine(
            _foundation().question_bank,
            OpenAICompatibleModel(primary["baseUrl"], primary["apiKey"],
                                  primary["model"]),
            OpenAICompatibleModel(reviewer["baseUrl"], reviewer["apiKey"],
                                  reviewer["model"]),
            threshold=float(config.get("threshold") or
                            _foundation().config.answer_confidence_threshold),
        )
    except (ValueError, TypeError):
        return None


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
    _persistent_account_id(str(phone), _accounts[str(phone)])
    credential_warning = ""
    if bool(data.get("remember")):
        try:
            _credential_store().set(
                "account:%s" % _accounts[str(phone)]["accountId"],
                {"phone": phone, "password": password})
        except CredentialError as exc:
            credential_warning = "登录成功，但凭证保存失败：%s" % exc
    global _current_phone
    _current_phone = str(phone)
    result = {
        "ok": True, "scheme": scheme, "student": student,
        "courses": courses,
        "accounts": _accounts_brief(),
        "current": _current_phone,
    }
    if credential_warning:
        result["warning"] = credential_warning
    return jsonify(result)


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


# ------------------------------------------------------------------ 持久化订单 API（v2，渐进替换旧内存任务）

_ORDER_KINDS = {"query", "sign", "study", "homework", "exam"}


def _order_account():
    phone = _arg_account() or _current_phone
    account, err = _require_account(phone)
    if err:
        return None, None, err
    return account, _persistent_account_id(phone, account), None


def _owned_order(order_id, account_id, include_items=True):
    order = _foundation().orders.get_order(order_id, include_items=include_items)
    return order if order and order.get("account_id") == account_id else None


@app.route("/api/v2/runtime")
def api_v2_runtime():
    runtime = _foundation()
    return jsonify({
        "ok": True,
        "schemaVersion": SCHEMA_VERSION,
        "databaseReady": runtime.database.path.exists(),
        "executors": runtime.executors.kinds(),
    })


@app.route("/api/v2/orders", methods=["GET", "POST"])
def api_v2_orders():
    _, account_id, err = _order_account()
    if err:
        return err
    repository = _foundation().orders
    if request.method == "GET":
        try:
            limit = int(request.args.get("limit") or 100)
        except ValueError:
            limit = 100
        return jsonify({
            "ok": True,
            "orders": repository.list_orders(account_id=account_id, limit=limit),
        })

    payload = request.get_json(force=True, silent=True) or {}
    kind = str(payload.get("kind") or "").strip()
    if kind not in _ORDER_KINDS:
        return jsonify({"ok": False, "message": "不支持的订单类型"}), 400
    raw_items = payload.get("items") or []
    if not isinstance(raw_items, list) or not raw_items:
        return jsonify({"ok": False, "message": "订单至少需要一个任务项"}), 400
    if len(raw_items) > 500:
        return jsonify({"ok": False, "message": "单个订单最多 500 个任务项"}), 400
    try:
        items = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            item_payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
            item_key = str(item.get("idempotencyKey") or "") or None
            if kind == "sign" and not item_key and item_payload.get("activeId"):
                item_key = "sign:%s:%s" % (account_id, item_payload["activeId"])
            items.append(OrderItemSpec(
                kind=str(item.get("kind") or kind), payload=item_payload,
                idempotency_key=item_key,
                requires_confirmation=bool(item.get("requiresConfirmation", False)),
                priority=int(item.get("priority") or 0),
            ))
        if len(items) != len(raw_items):
            raise ValueError("任务项格式错误")
        order = repository.create_order(
            account_id, kind, items,
            payload=payload.get("payload") if isinstance(payload.get("payload"), dict) else {},
            policy=payload.get("policy") if isinstance(payload.get("policy"), dict) else {},
            idempotency_key=str(payload.get("idempotencyKey") or "") or None,
            queue=bool(payload.get("queue", True)),
        )
    except (OrderError, ValueError, TypeError) as exc:
        return jsonify({"ok": False, "message": str(exc)}), 409
    _foundation().workers.wake()
    return jsonify({"ok": True, "order": order}), 201


@app.route("/api/v2/assessments/prepare", methods=["POST"])
def api_v2_assessment_prepare():
    """Create one explicit, user-initiated read/answer-draft order."""
    account, account_id, err = _order_account()
    if err:
        return err
    payload = request.get_json(force=True, silent=True) or {}
    kind = str(payload.get("kind") or "").strip()
    if kind not in {"homework", "exam"}:
        return jsonify({"ok": False, "message": "kind 必须是 homework 或 exam"}), 400
    try:
        url = validate_assessment_url(payload.get("url"))
    except AssessmentError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    course_id = str(payload.get("courseId") or "").strip()
    clazz_id = str(payload.get("clazzId") or "").strip()
    if course_id and not any(
            str(course.get("courseId")) == course_id and
            (not clazz_id or str(course.get("clazzId")) == clazz_id)
            for course in account.get("courses") or []):
        return jsonify({"ok": False, "message": "课程不属于当前账号"}), 403
    request_key = str(payload.get("idempotencyKey") or "").strip()
    if not request_key or len(request_key) > 200:
        return jsonify({"ok": False,
                        "message": "需要不超过 200 字符的 idempotencyKey"}), 400
    idempotency_key = "assessment:%s:%s" % (account_id, request_key)
    existing = _foundation().orders.find_by_idempotency_key(
        idempotency_key, include_items=True)
    if existing:
        return jsonify({"ok": True, "order": existing, "duplicate": True})
    item_payload = {
        "url": url, "assessmentKind": kind,
        "courseId": course_id, "clazzId": clazz_id,
        "title": str(payload.get("title") or "")[:500],
    }
    try:
        order = _foundation().orders.create_order(
            account_id, kind,
            [OrderItemSpec("assessment_prepare", item_payload,
                           idempotency_key=idempotency_key + ":prepare")],
            payload={"title": item_payload["title"], "courseId": course_id},
            policy={"continueOnError": False},
            idempotency_key=idempotency_key,
        )
    except OrderError as exc:
        existing = _foundation().orders.find_by_idempotency_key(
            idempotency_key, include_items=True)
        if existing:
            return jsonify({"ok": True, "order": existing, "duplicate": True})
        return jsonify({"ok": False, "message": str(exc)}), 409
    _foundation().workers.wake()
    return jsonify({"ok": True, "order": order, "duplicate": False}), 201


@app.route("/api/v2/orders/<order_id>")
def api_v2_order_detail(order_id):
    _, account_id, err = _order_account()
    if err:
        return err
    order = _owned_order(order_id, account_id)
    if not order:
        return jsonify({"ok": False, "message": "订单不存在"}), 404
    return jsonify({"ok": True, "order": order})


@app.route("/api/v2/orders/<order_id>/events")
def api_v2_order_events(order_id):
    _, account_id, err = _order_account()
    if err:
        return err
    if not _owned_order(order_id, account_id, include_items=False):
        return jsonify({"ok": False, "message": "订单不存在"}), 404
    try:
        after_id = int(request.args.get("afterId") or 0)
    except ValueError:
        after_id = 0
    return jsonify({"ok": True,
                    "events": _foundation().orders.events(order_id, after_id)})


@app.route("/api/v2/orders/<order_id>/confirm", methods=["POST"])
def api_v2_order_confirm(order_id):
    _, account_id, err = _order_account()
    if err:
        return err
    order = _owned_order(order_id, account_id)
    if not order:
        return jsonify({"ok": False, "message": "订单不存在"}), 404
    payload = request.get_json(force=True, silent=True) or {}
    item_id = str(payload.get("itemId") or "")
    if not item_id or not any(item["id"] == item_id for item in order["items"]):
        return jsonify({"ok": False, "message": "待确认任务项不存在"}), 404
    try:
        confirmed = _foundation().orders.confirm_item(
            item_id, str(payload.get("note") or "本地界面确认"))
    except (OrderError, InvalidTransition) as exc:
        return jsonify({"ok": False, "message": str(exc)}), 409
    return jsonify({"ok": True, "order": confirmed})


@app.route("/api/v2/orders/<order_id>/cancel", methods=["POST"])
def api_v2_order_cancel(order_id):
    _, account_id, err = _order_account()
    if err:
        return err
    if not _owned_order(order_id, account_id, include_items=False):
        return jsonify({"ok": False, "message": "订单不存在"}), 404
    cancelled = _foundation().orders.request_cancel(order_id)
    _foundation().workers.wake()
    return jsonify({"ok": True, "order": cancelled})


@app.route("/api/v2/orders/<order_id>/resume", methods=["POST"])
def api_v2_order_resume(order_id):
    _, account_id, err = _order_account()
    if err:
        return err
    if not _owned_order(order_id, account_id, include_items=False):
        return jsonify({"ok": False, "message": "订单不存在"}), 404
    payload = request.get_json(force=True, silent=True) or {}
    try:
        resumed = _foundation().orders.resume_order(
            order_id,
            verified_remote_state=bool(payload.get("verifiedRemoteState", False)))
    except (OrderError, InvalidTransition) as exc:
        return jsonify({"ok": False, "message": str(exc)}), 409
    _foundation().workers.wake()
    return jsonify({"ok": True, "order": resumed})


@app.route("/api/v2/worker/tick", methods=["POST"])
def api_v2_worker_tick():
    """Execute at most one supported queued order.

    This local endpoint is the bridge used by the current UI.  The desktop and
    headless service will call the same worker from their persistent worker
    loop, without exposing a remote approval surface.
    """
    _, _, err = _order_account()
    if err:
        return err
    runtime = _foundation()
    worker = OrderWorker(runtime.orders, runtime.executors,
                         "flask-local-worker", lease_seconds=120)
    order = worker.run_once()
    warning = _send_order_notification(order) if order else ""
    result = {"ok": True, "ran": order is not None, "order": order}
    if warning:
        result["notificationWarning"] = warning
    return jsonify(result)


@app.route("/api/v2/workers", methods=["GET", "POST", "DELETE"])
def api_v2_workers():
    _, _, err = _order_account()
    if err:
        return err
    workers = _foundation().workers
    if request.method == "POST":
        recovered = workers.start()
        return jsonify({"ok": True, "recoveredOrders": recovered,
                        "workers": workers.snapshot()})
    if request.method == "DELETE":
        stopped = workers.stop(timeout=10)
        return jsonify({"ok": stopped, "workers": workers.snapshot()}), \
            (200 if stopped else 202)
    return jsonify({"ok": True, "workers": workers.snapshot()})


def _send_order_notification(order):
    status = (order or {}).get("status")
    if status not in {"waiting_confirmation", "succeeded", "partial", "failed"}:
        return ""
    config = _wxpusher_config(order["account_id"])
    if not config.get("appToken") or not config.get("uids"):
        return ""
    if status == "waiting_confirmation":
        event_type, title = "action_required", "任务需要本地处理"
    elif status == "failed":
        event_type, title = "task_failed", "任务执行失败"
    else:
        event_type, title = "order_finished", "订单执行完成"
    client = WxPusherClient(
        config["appToken"], config["uids"],
        endpoint=_foundation().config.wxpusher_endpoint)
    service = NotificationService(_foundation().database, client)
    try:
        service.publish(Notification(
            event_type, title,
            "订单 %s\n类型：%s\n状态：%s\n请回到本地程序查看详情。" %
            (order["id"][:8], order.get("kind") or "-", status),
            order_id=order["id"]))
    except NotificationError as exc:
        return str(exc)
    return ""


def _masked_uid(uid):
    uid = str(uid or "")
    if len(uid) <= 8:
        return "*" * len(uid)
    return "%s***%s" % (uid[:4], uid[-4:])


@app.route("/api/v2/settings/wxpusher", methods=["GET", "PUT", "DELETE"])
def api_v2_wxpusher_settings():
    _, account_id, err = _order_account()
    if err:
        return err
    try:
        store = _credential_store()
        if request.method == "GET":
            config = store.get(_wxpusher_key(account_id)) or {}
            return jsonify({
                "ok": True,
                "configured": bool(config.get("appToken") and config.get("uids")),
                "uids": [_masked_uid(uid) for uid in config.get("uids") or []],
            })
        if request.method == "DELETE":
            store.delete(_wxpusher_key(account_id))
            return jsonify({"ok": True})
        payload = request.get_json(force=True, silent=True) or {}
        app_token = str(payload.get("appToken") or "").strip()
        uids = [str(uid).strip() for uid in payload.get("uids") or []
                if str(uid).strip()]
        if not app_token or not uids:
            return jsonify({"ok": False,
                            "message": "请填写 WxPusher appToken 和至少一个 UID"}), 400
        store.set(_wxpusher_key(account_id), {
            "appToken": app_token, "uids": uids,
        })
    except CredentialError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 503
    return jsonify({"ok": True, "configured": True,
                    "uids": [_masked_uid(uid) for uid in uids]})


@app.route("/api/v2/settings/wxpusher/test", methods=["POST"])
def api_v2_wxpusher_test():
    _, account_id, err = _order_account()
    if err:
        return err
    config = _wxpusher_config(account_id)
    if not config.get("appToken") or not config.get("uids"):
        return jsonify({"ok": False, "message": "WxPusher 尚未配置"}), 409
    client = WxPusherClient(
        config["appToken"], config["uids"],
        endpoint=_foundation().config.wxpusher_endpoint)
    try:
        result = client.send(Notification(
            "test", "学习通助手测试消息", "WxPusher 配置成功。"))
    except NotificationError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 502
    return jsonify({"ok": True, "messageId": result.message_id})


def _public_model_config(model):
    model = model or {}
    return {
        "baseUrl": str(model.get("baseUrl") or ""),
        "model": str(model.get("model") or ""),
        "hasApiKey": bool(model.get("apiKey")),
    }


def _validated_model_config(payload, existing):
    if not isinstance(payload, dict):
        raise ValueError("模型配置格式错误")
    base_url = str(payload.get("baseUrl") or "").strip().rstrip("/")
    model = str(payload.get("model") or "").strip()
    api_key = str(payload.get("apiKey") or existing.get("apiKey") or "").strip()
    # Constructing a provider performs the URL security validation as well.
    OpenAICompatibleModel(base_url, api_key or "placeholder", model or "placeholder")
    if not model or not api_key:
        raise ValueError("每个模型都需要 baseUrl、model 和 apiKey")
    return {"baseUrl": base_url, "model": model, "apiKey": api_key}


@app.route("/api/v2/settings/ai-models", methods=["GET", "PUT", "DELETE"])
def api_v2_ai_model_settings():
    _, account_id, err = _order_account()
    if err:
        return err
    try:
        store = _credential_store()
        existing = store.get(_ai_models_key(account_id)) or {}
        if request.method == "GET":
            return jsonify({
                "ok": True,
                "configured": _answer_engine(account_id) is not None,
                "primary": _public_model_config(existing.get("primary")),
                "reviewer": _public_model_config(existing.get("reviewer")),
                "threshold": float(existing.get("threshold") or
                                   _foundation().config.answer_confidence_threshold),
            })
        if request.method == "DELETE":
            store.delete(_ai_models_key(account_id))
            return jsonify({"ok": True})
        payload = request.get_json(force=True, silent=True) or {}
        primary = _validated_model_config(
            payload.get("primary"), existing.get("primary") or {})
        reviewer = _validated_model_config(
            payload.get("reviewer"), existing.get("reviewer") or {})
        threshold = float(payload.get("threshold") or
                          _foundation().config.answer_confidence_threshold)
        if not 0.5 <= threshold <= 1.0:
            raise ValueError("置信度阈值必须在 0.5 到 1.0 之间")
        config = {"primary": primary, "reviewer": reviewer,
                  "threshold": threshold}
        store.set(_ai_models_key(account_id), config)
    except (CredentialError, ValueError, TypeError) as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    warning = ""
    if (primary["baseUrl"], primary["model"]) == \
            (reviewer["baseUrl"], reviewer["model"]):
        warning = "主模型和复核模型相同，无法提供真正独立的交叉复核"
    return jsonify({
        "ok": True, "configured": True,
        "primary": _public_model_config(primary),
        "reviewer": _public_model_config(reviewer),
        "threshold": threshold, "warning": warning,
    })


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
        if sign_type in {"手势签到", "签到码签到"}:
            # Establish the same mobile-page state as the official client.
            try:
                presign_html = signer.pre_sign(course_id, class_id, active_id)
            except requests.RequestException:
                presign_html = ""
        elif sign_type == "二维码签到":
            # 预签到页面可能含二维码；同时尝试二维码图片接口
            try:
                presign_html = signer.pre_sign(course_id, class_id, active_id)
            except requests.RequestException:
                presign_html = ""
            qrcode = signer.get_qrcode_image(active_id)
        elif sign_type == "位置签到":
            try:
                presign_html = signer.pre_sign(course_id, class_id, active_id)
            except requests.RequestException:
                presign_html = ""
    except (SignError, requests.RequestException) as exc:
        return jsonify({"ok": False, "message": "签到详情获取失败：%s" % exc}), 500
    # 教师指定地点只用于提示与位置展示，不能冒充学生当前位置。
    required_location = None
    text, lat, lng = Signer.extract_location(detail)
    if text:
        required_location = {"text": text,
                             "range": str(detail.get("locationRange") or "")}
        # 位置签到不向学生下发教师精确坐标，这里把坐标补全后返回给前端
        # 展示：优先用 detail 下发的坐标，为空则用文字地址反查经纬度。
        if lat not in ("", "-1", "0", "0.0") and \
                lng not in ("", "-1", "0", "0.0"):
            try:
                required_location["latitude"] = float(lat)
                required_location["longitude"] = float(lng)
            except (TypeError, ValueError):
                pass
        else:
            geo_lat, geo_lng = Signer.geocode_address(text)
            if geo_lat is not None and geo_lng is not None:
                required_location["latitude"] = geo_lat
                required_location["longitude"] = geo_lng
    return jsonify({
        "ok": True,
        "signType": sign_type,
        "signcode": Signer.extract_sign_code(detail),
        # ifopenAddress=1 表示该签到（含手势/签到码）要求上报位置
        "ifopenAddress": int(detail.get("ifopenAddress") or 0),
        "requiredLocation": required_location,
        "photos": photos,
        "qrcode": qrcode,
    })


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


@app.route("/api/sign/reverse-geocode")
def api_sign_reverse_geocode():
    """坐标 → 中文地址（百度逆地理编码），用于自动填充当前位置描述。"""
    latitude = request.args.get("latitude", "")
    longitude = request.args.get("longitude", "")
    if not (latitude and longitude):
        return jsonify({"ok": False, "message": "缺少 latitude/longitude"}), 400
    address = Signer.reverse_geocode(latitude, longitude)
    if not address:
        return jsonify({"ok": False, "message": "地址解析失败"}), 502
    return jsonify({"ok": True, "address": address})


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
    sign_code = str(payload.get("signCode") or "").strip()
    # 本人手动完成官方交互式验证码后得到的二次验证令牌（可为空）
    validate = str(payload.get("validate") or "").strip()
    signer = Signer(account["client"])
    try:
        # 已签到则直接返回，避免重复提交触发风控
        attended = signer.attend_status(active_id)
        if attended is True:
            return jsonify({"ok": True, "message": "已签到过，无需重复签到"})
        if attended is None:
            return jsonify({"ok": False,
                            "message": "无法确认当前签到状态，已阻止重复提交"}), 409
        # 手势 / 签到码：提交前先用官方校验接口确认（平台不公开码，
        # 手动输入的码先经 checkSignCode 验证，错误则不消耗提交）
        if sign_code:
            code_ok, code_message = signer.check_sign_code(active_id, sign_code)
            if code_ok is False:
                return jsonify({"ok": False, "message": code_message}), 400
            if code_ok is None:
                return jsonify({"ok": False,
                                "message": "无法校验手势/签到码（%s），已阻止提交"
                                           % code_message}), 502
        signer.pre_sign(course_id, class_id, active_id)
        ok, message = signer.do_sign(active_id, name=name, object_id=object_id,
                                     address=address, latitude=latitude,
                                     longitude=longitude, course_id=course_id,
                                     sign_code=sign_code, validate=validate)
    except CaptchaRequired:
        # 触发图形验证码：通知前端弹出官方验证码组件，由本人手动
        # 完成验证后携带 validate 令牌重新调用本接口
        return jsonify({"ok": False, "needCaptcha": True,
                        "message": "签到要求图形验证码，请本人手动完成验证"})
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
    app.config["XXT_BACKGROUND_WORKERS"] = True
    runtime = _foundation()
    try:
        app.run(host="127.0.0.1", port=8000, threaded=True)
    finally:
        runtime.workers.stop(timeout=10)
