# -*- coding: utf-8 -*-
"""学习通远程签到模块。

支持类型：
- 普通签到 / 手势签到 / 签到码签到：直接提交（手势/签到码由服务端校验，无需回传）
- 拍照签到：复用他人已提交照片 / 云盘照片 / 上传自己的照片（→ objectId）
- 位置签到：读取活动要求的地点与坐标，远程按该位置提交（无视实际位置）

接口链路（学习通移动端协议）：
- 预签到    GET  mobilelearn.chaoxing.com/newsign/preSign（提交前必须执行一次）
- 活动详情  GET  mobilelearn.chaoxing.com/v2/apis/active/getPPTActiveInfo
- 提交签到  GET  mobilelearn.chaoxing.com/pptSign/stuSignajax（成功返回文本 success）
- 网盘 token GET  pan-yz.chaoxing.com/api/token/uservalid
- 图片上传  POST pan-yz.chaoxing.com/upload（multipart，返回 objectId）
"""

import re

import requests

PRE_SIGN = "https://mobilelearn.chaoxing.com/newsign/preSign"
STU_SIGN_AJAX = "https://mobilelearn.chaoxing.com/pptSign/stuSignajax"
ACTIVE_INFO = "https://mobilelearn.chaoxing.com/v2/apis/active/getPPTActiveInfo"
PAN_TOKEN = "https://pan-yz.chaoxing.com/api/token/uservalid"
PAN_UPLOAD = "https://pan-yz.chaoxing.com/upload"

# 照片 objectId（ananas 图片 URL 中 32 位十六进制段）
RE_PHOTO_OBJECTID = re.compile(
    r"p\.ananas\.chaoxing\.com/star3/[a-zA-Z0-9_]*/([a-f0-9]{32})")


class SignError(Exception):
    """签到流程异常。"""


class Signer:
    """基于已登录会话的远程签到执行器。"""

    def __init__(self, client):
        self.client = client
        self.session = client.session
        self.uid = self.session.cookies.get("UID") or \
            self.session.cookies.get("_uid") or ""
        self.fid = self.session.cookies.get("fid") or ""

    # -------------------------------------------------------------- 基础接口

    def pre_sign(self, course_id, class_id, active_id):
        """预签到（所有签到提交前必须执行一次）。

        返回页面文本；拍照签到的页面里包含他人已提交的照片。
        """
        response = self.session.get(PRE_SIGN, params={
            "courseId": course_id,
            "classId": class_id,
            "activePrimaryId": active_id,
            "general": "1",
            "sys": "1",
            "ls": "1",
            "appType": "15",
            "tid": "",
            "uid": self.uid,
            "ut": "s",
        }, timeout=self.client.timeout)
        self.client._dump("presign_%s.html" % active_id, response.text or "")
        return response.text or ""

    def get_qrcode_image(self, active_id):
        """获取二维码签到的二维码图片（base64 data URI）。

        学习通二维码由服务端动态生成（约 10 秒一变），此处代理获取
        当前二维码供学生用手机学习通 App 扫码。失败返回空串。
        """
        import base64
        for path in ("pptSign/qrCodeStuLogin", "pptSign/qrCodeImage"):
            try:
                response = self.session.get(
                    "https://mobilelearn.chaoxing.com/" + path,
                    params={"activeId": active_id, "uid": self.uid},
                    headers={"Referer": PRE_SIGN}, timeout=self.client.timeout)
                content_type = response.headers.get("Content-Type", "")
                if response.status_code == 200 and "image" in content_type \
                        and response.content:
                    return "data:%s;base64,%s" % (
                        content_type, base64.b64encode(response.content).decode())
            except requests.RequestException:
                continue
        return ""

    def get_detail(self, active_id):
        """活动详情：签到类型/手势码/位置要求/是否需要照片。"""
        response = self.session.get(ACTIVE_INFO,
                                    params={"activeId": active_id},
                                    timeout=self.client.timeout)
        self.client._dump("detail_%s.json" % active_id, response.text)
        try:
            data = response.json().get("data") or {}
        except ValueError:
            raise SignError("活动详情返回非 JSON（HTTP %s）" % response.status_code)
        return data if isinstance(data, dict) else {}

    @staticmethod
    def extract_location(detail):
        """从活动详情提取教师指定位置（兼容多种字段命名）。

        已知字段：locationText / locationLatitude / locationLongitude，
        部分版本使用 lat/lng 或嵌套 location 对象。
        """
        text = str(detail.get("locationText") or
                   (detail.get("location") or {}).get("text") or "")
        lat = str(detail.get("locationLatitude") or
                  detail.get("locationLat") or
                  (detail.get("location") or {}).get("latitude") or
                  detail.get("lat") or "")
        lng = str(detail.get("locationLongitude") or
                  detail.get("locationLng") or
                  detail.get("locationLon") or
                  (detail.get("location") or {}).get("longitude") or
                  detail.get("lng") or "")
        return text, lat, lng

    def get_activity_photos(self, course_id, class_id, active_id):
        """获取拍照签到活动中他人已提交的照片 objectId 列表（去重）。

        来源：预签到页面里渲染的「大家都在传」照片墙。
        """
        html = self.pre_sign(course_id, class_id, active_id)
        seen, photos = set(), []
        for object_id in RE_PHOTO_OBJECTID.findall(html):
            if object_id not in seen:
                seen.add(object_id)
                photos.append(object_id)
        return photos

    # -------------------------------------------------------------- 照片上传

    def upload_photo(self, file_bytes, filename="photo.jpg"):
        """上传自己的照片到学习通云盘，返回 objectId。"""
        if not file_bytes:
            raise SignError("照片内容为空")
        # 1. 获取云盘 token
        response = self.session.get(PAN_TOKEN, timeout=self.client.timeout)
        try:
            token = (response.json() or {}).get("_token") or ""
        except ValueError:
            raise SignError("云盘 token 获取失败（HTTP %s）" % response.status_code)
        if not token:
            raise SignError("云盘 token 为空（登录态可能失效）")
        # 2. 上传图片
        response = self.session.post(
            PAN_UPLOAD, params={"_token": token},
            data={"puid": self.uid},
            files={"file": (filename, file_bytes, "image/jpeg")},
            timeout=self.client.timeout)
        try:
            payload = response.json()
        except ValueError:
            raise SignError("照片上传返回非 JSON（HTTP %s）" % response.status_code)
        object_id = payload.get("objectId") or ""
        if not object_id:
            raise SignError("照片上传未返回 objectId：%s" % payload)
        return object_id

    # -------------------------------------------------------------- 提交签到

    def do_sign(self, active_id, name="", object_id="",
                address="", latitude="", longitude=""):
        """提交签到，返回 (是否成功, 消息)。

        - 普通签到 / 手势签到 / 签到码签到：仅 activeId 即可
        - 拍照签到：带 object_id（照片 objectId）
        - 位置签到：带 address + latitude + longitude（可传活动要求的坐标）
        """
        params = {
            "activeId": active_id,
            "uid": self.uid,
            "clientip": "",
            "useragent": "",
            "latitude": "-1",
            "longitude": "-1",
            "appType": "15",
            "fid": self.fid,
            "name": name,
        }
        if object_id:
            params["objectId"] = object_id
        if address:
            # 位置签到：必须提交有效坐标（空坐标会被服务端按 0,0 计算，
            # 报「距指定地点上万千位米，不在可签到范围内」）
            if not (latitude and longitude and
                    latitude not in ("0", "0.0") and
                    longitude not in ("0", "0.0")):
                return False, ("未能获取教师指定位置的经纬度，"
                               "已阻止提交（避免位置校验失败）")
            params["address"] = address
            params["latitude"] = latitude
            params["longitude"] = longitude
            params["ifTiJiao"] = "1"
        response = self.session.get(STU_SIGN_AJAX, params=params,
                                    timeout=self.client.timeout)
        text = (response.text or "").strip()
        if text == "success":
            return True, "签到成功"
        return False, text or "未知响应（HTTP %s）" % response.status_code
