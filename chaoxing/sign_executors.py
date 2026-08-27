# -*- coding: utf-8 -*-
"""Conservative unattended sign executor (confirmed strategy B)."""

from typing import Any, Callable, Dict

from . import parsers
from .signer import CaptchaRequired, Signer
from .worker import (
    ExecutionContext, ExecutorRegistry, NeedsConfirmation, TaskFailed,
)


AccountProvider = Callable[[str], Dict[str, Any]]
SignerFactory = Callable[[Any], Signer]


class SignExecutors:
    def __init__(self, account_provider: AccountProvider,
                 signer_factory: SignerFactory = Signer):
        self.account_provider = account_provider
        self.signer_factory = signer_factory

    def register(self, registry: ExecutorRegistry) -> None:
        registry.register("sign_submit", self.submit)

    def submit(self, context: ExecutionContext) -> Dict[str, Any]:
        account = self.account_provider(context.order["account_id"])
        if not account or not account.get("client"):
            raise TaskFailed("账号当前未登录，请重新登录后恢复订单",
                             "ACCOUNT_NOT_LOGGED_IN")
        payload = context.item.get("payload") or {}
        active_id = str(payload.get("activeId") or "")
        course_id = str(payload.get("courseId") or "")
        clazz_id = str(payload.get("clazzId") or payload.get("classId") or "")
        if not active_id or not course_id or not clazz_id:
            raise TaskFailed("签到任务缺少 activeId/courseId/clazzId",
                             "INVALID_SIGN_PAYLOAD")

        signer = self.signer_factory(account["client"])
        attended = signer.attend_status(active_id)
        if attended is True:
            return {"alreadySigned": True, "message": "服务端确认已签到，无需重复提交"}
        if attended is None:
            raise TaskFailed("无法确认当前签到状态，已阻止提交以避免重复签到",
                             "ATTEND_STATUS_UNKNOWN")

        detail = signer.get_detail(active_id)
        sign_type = parsers.classify_sign_type(detail)
        kwargs: Dict[str, Any] = {}
        if sign_type == "普通签到":
            pass
        elif sign_type in {"手势签到", "签到码签到"}:
            # 仅使用学生端接口公开的 signCode；平台未公开时转本地
            # 手动输入，不伪造或猜测。
            sign_code = signer.extract_sign_code(detail)
            if not sign_code:
                raise NeedsConfirmation(
                    "平台未向学生端公开%s的码，请回到本地界面手动输入后提交"
                    % sign_type,
                    {"signType": sign_type, "activeId": active_id})
            kwargs["sign_code"] = sign_code
        elif sign_type == "拍照签到":
            object_id = str(payload.get("presetObjectId") or "")
            if not object_id:
                raise NeedsConfirmation(
                    "账号未配置预设签到照片，请回到本地界面选择自己的照片",
                    {"signType": sign_type, "activeId": active_id})
            kwargs["object_id"] = object_id
        elif sign_type == "位置签到":
            pass  # 位置要求统一在下方按 ifopenAddress 处理
        else:
            raise NeedsConfirmation(
                "%s不能无人值守提交，请回到本地界面处理" % sign_type,
                {"signType": sign_type, "activeId": active_id})

        # 任何签到类型（手势/签到码/拍照/普通）只要开启
        # ifopenAddress=1 都必须携带有效位置提交，否则服务端返回
        # errorLocation；位置签到本身必然要求位置
        if sign_type == "位置签到" or int(detail.get("ifopenAddress") or 0) == 1:
            preset = payload.get("locationPreset") or {}
            address = str(preset.get("address") or "")
            latitude = str(preset.get("latitude") or "")
            longitude = str(preset.get("longitude") or "")
            if not address or not latitude or not longitude:
                raise NeedsConfirmation(
                    "本签到要求上报位置（%s），账号未配置完整的位置预设，"
                    "请回到本地界面获取定位后提交" % sign_type,
                    {"signType": sign_type, "activeId": active_id,
                     "locationRequired": True})
            kwargs.update(address=address, latitude=latitude,
                          longitude=longitude)

        # 公开的手势/签到码提交前先用官方校验接口确认，错误不消耗提交
        if kwargs.get("sign_code"):
            code_ok, code_message = signer.check_sign_code(
                active_id, kwargs["sign_code"])
            if code_ok is False:
                raise TaskFailed(code_message or "手势/签到码校验未通过",
                                 "SIGN_CODE_REJECTED")

        signer.pre_sign(course_id, clazz_id, active_id)
        student = account.get("student") or {}
        try:
            ok, message = signer.do_sign(
                active_id, name=str(payload.get("name") or student.get("name") or ""),
                course_id=course_id, **kwargs)
        except CaptchaRequired:
            # 触发图形验证码：无人值守无法代过交互式验证，
            # 转交本人回本地界面手动完成后重新提交
            raise NeedsConfirmation(
                "本签到触发了图形验证码，请回到本地界面手动完成验证后提交",
                {"signType": sign_type, "activeId": active_id,
                 "captchaRequired": True})
        if not ok:
            raise TaskFailed(message or "签到接口拒绝提交", "SIGN_REJECTED")
        return {"alreadySigned": False, "signType": sign_type,
                "message": message or "签到成功"}
