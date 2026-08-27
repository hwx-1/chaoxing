# -*- coding: utf-8 -*-
"""学习通远程签到模块。

支持类型：
- 普通签到：直接提交
- 手势签到 / 签到码签到：使用学生端公开或用户本机输入的码
- 拍照签到：复用他人已提交照片 / 云盘照片 / 上传自己的照片（→ objectId）
- 位置签到：只提交当前设备定位或账号自己的位置预设

接口链路（学习通移动端协议）：
- 预签到    GET  mobilelearn.chaoxing.com/newsign/preSign（提交前必须执行一次）
- 活动详情  GET  mobilelearn.chaoxing.com/v2/apis/active/getPPTActiveInfo
- 提交签到  GET  mobilelearn.chaoxing.com/pptSign/stuSignajax（成功返回文本 success）
- 网盘 token GET  pan-yz.chaoxing.com/api/token/uservalid
- 图片上传  POST pan-yz.chaoxing.com/upload（multipart，返回 objectId）
"""

import json
import re

import requests

PRE_SIGN = "https://mobilelearn.chaoxing.com/newsign/preSign"
STU_SIGN_AJAX = "https://mobilelearn.chaoxing.com/pptSign/stuSignajax"
ACTIVE_INFO = "https://mobilelearn.chaoxing.com/v2/apis/active/getPPTActiveInfo"
ATTEND_INFO = "https://mobilelearn.chaoxing.com/v2/apis/sign/getAttendInfo"
CHECK_SIGN_CODE = ("https://mobilelearn.chaoxing.com/widget/sign/"
                   "pcStuSignController/checkSignCode")
PAN_TOKEN = "https://pan-yz.chaoxing.com/api/token/uservalid"
PAN_UPLOAD = "https://pan-yz.chaoxing.com/upload"
# 百度地图地理编码（学习通 presign 页面内置的浏览器端 AK，用于把教师
# 文字地址反查成 BD09 坐标，仅作位置展示，不冒充学生当前位置）
BAIDU_GEOCODE = "https://api.map.baidu.com/geocoding/v3/"
# 百度逆地理编码：BD09 坐标 → 中文地址，用于签到时自动填充当前位置描述
BAIDU_REVERSE_GEOCODE = "https://api.map.baidu.com/regeocoding/v3/"
BAIDU_AK = "xYjRz7D6pjc3xV516qReaRgcTdoZTyxP"

# 学习通 App（手机端）UA：位置签到等活动校验客户端类型，
# 电脑端 UA 会被拒绝（「不支持电脑端签到」），需模拟手机 App 会话
MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0_3 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 "
    "(schild:eaf4fb193ec970c0a9775e2a27b0232b) (device:iPhone11,2) "
    "Language/zh-Hans com.ssreader.ChaoXingStudy/"
    "ChaoXingStudy_3_6.0.2_ios_phone_202209281930_99 "
    "(@Kalimdor)_1665876591620212942"
)

# 照片 objectId（ananas 图片 URL 中 32 位十六进制段）
RE_PHOTO_OBJECTID = re.compile(
    r"p\.ananas\.chaoxing\.com/star3/[a-zA-Z0-9_]*/([a-f0-9]{32})")

# 位置签到距离校验报错（距离可能为科学计数法，如 1.2363321E7）
RE_DISTANCE_ERROR = re.compile(r'距教师指定签到地点([\d.]+(?:[eE][+-]?\d+)?)米')


class SignError(Exception):
    """签到流程异常。"""


class CaptchaRequired(SignError):
    """签到触发了图形验证码（交互式验证），需本人手动完成后携带
    validate 令牌重新提交。由上层转换为前端可渲染的验证码流程。"""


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
        """预签到（所有签到提交前必须执行一次，模拟手机 App）。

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
        }, headers={"User-Agent": MOBILE_UA}, timeout=self.client.timeout)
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
                                    headers={"User-Agent": MOBILE_UA},
                                    timeout=self.client.timeout)
        self.client._dump("detail_%s.json" % active_id, response.text)
        try:
            data = response.json().get("data") or {}
        except ValueError:
            raise SignError("活动详情返回非 JSON（HTTP %s）" % response.status_code)
        return data if isinstance(data, dict) else {}

    def attend_status(self, active_id):
        """查询本人签到结果。

        返回 True=已签到、False=明确未签到、None=接口异常或结果未知。
        提交类任务必须区分 False 和 None，避免状态查询失败后重复提交。
        """
        try:
            response = self.session.get(ATTEND_INFO, params={
                "activeId": active_id, "moreClassAttendEnc": "",
            }, headers={"User-Agent": MOBILE_UA},
                timeout=self.client.timeout)
            data = response.json().get("data") or {}
            if not data:
                return None
            return int(data.get("status") or 0) == 1
        except (ValueError, requests.RequestException):
            return None

    def check_attend(self, active_id):
        """向后兼容的布尔接口；仅明确已签到时返回 True。"""
        return self.attend_status(active_id) is True

    def check_sign_code(self, active_id, sign_code):
        """提交前校验手势 / 签到码（官方预签到页面同款接口）。

        返回 (是否正确, 提示消息)：
        - (True, "")               码正确，可以提交
        - (False, "手势/签到码不正确…")  码错误（result=0）
        - (False, errorMsg)        触发暴力破解封禁（result=-1，带官方提示）
        - (None, "…")              校验接口异常（网络/非 JSON），无法确认
        """
        if not sign_code:
            return None, "手势/签到码为空"
        try:
            response = self.session.get(CHECK_SIGN_CODE, params={
                "activeId": active_id, "signCode": sign_code,
            }, headers={"User-Agent": MOBILE_UA, "Referer": PRE_SIGN},
                timeout=self.client.timeout)
            data = response.json()
        except (ValueError, requests.RequestException) as exc:
            return None, "校验接口异常：%s" % exc
        result = int(data.get("result") or 0)
        if result == 1:
            return True, ""
        if result == -1:
            return False, str(data.get("errorMsg") or
                              "多次校验失败已触发封禁，请稍后再试")
        return False, "手势/签到码不正确（服务端校验未通过）"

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

    @staticmethod
    def geocode_address(address):
        """教师文字地址 → BD09 坐标（经纬度），仅用于前端位置展示。

        位置签到不向学生下发教师精确坐标（locationLatitude 等为空），
        只有文字地址；这里用百度地理编码把文字反查成坐标，返回
        (lat, lng)。失败或无结果返回 (None, None)。
        """
        if not address:
            return None, None
        try:
            response = requests.get(BAIDU_GEOCODE, params={
                "address": address, "output": "json", "ak": BAIDU_AK,
            }, timeout=10)
            data = response.json()
        except (requests.RequestException, ValueError):
            return None, None
        # 精确/模糊命中都算成功（status==0）
        if data.get("status") != 0:
            return None, None
        location = (data.get("result") or {}).get("location") or {}
        try:
            lat = float(location.get("lat"))
            lng = float(location.get("lng"))
        except (TypeError, ValueError):
            return None, None
        if not lat or not lng:
            return None, None
        return lat, lng

    @staticmethod
    def reverse_geocode(latitude, longitude):
        """BD09 坐标 → 中文地址（百度逆地理编码），用于自动填充位置描述。

        返回地址字符串；失败或无结果返回 ""。
        """
        try:
            lat_value = float(latitude)
            lng_value = float(longitude)
        except (TypeError, ValueError):
            return ""
        if not (lat_value and lng_value):
            return ""
        try:
            response = requests.get(BAIDU_REVERSE_GEOCODE, params={
                "location": "%s,%s" % (lat_value, lng_value),
                "output": "json", "ak": BAIDU_AK,
            }, timeout=10)
            data = response.json()
        except (requests.RequestException, ValueError):
            return ""
        if data.get("status") != 0:
            return ""
        return str((data.get("result") or {}).get("formatted_address") or "")

    @staticmethod
    def extract_sign_code(detail):
        """Read a code only when the authenticated student API exposes it."""
        for key in ("signCode", "signcode", "code", "gestureCode"):
            value = detail.get(key)
            if value not in (None, ""):
                return str(value)
        content = detail.get("content")
        if isinstance(content, str) and content.strip().startswith("{"):
            try:
                content = json.loads(content)
            except ValueError:
                content = {}
        if isinstance(content, dict):
            for key in ("signCode", "signcode", "code", "gestureCode"):
                value = content.get(key)
                if value not in (None, ""):
                    return str(value)
        return ""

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

    @staticmethod
    def parse_distance_error(message):
        """解析「距教师指定签到地点X米」报错，返回米数（float）；无匹配返回 None。"""
        match = RE_DISTANCE_ERROR.search(message or "")
        if not match:
            return None
        try:
            return float(match.group(1))
        except ValueError:
            return None

    def do_sign(self, active_id, name="", object_id="", address="",
                latitude="", longitude="", course_id="", tag="", sign_code="",
                validate=""):
        """提交签到（模拟手机 App），返回 (是否成功, 消息)。

        - 普通签到：仅 activeId 即可
        - 手势签到 / 签到码签到：可带学生端公开或本机输入的 sign_code
        - 拍照签到：带 object_id（照片 objectId）
        - 位置签到：带 address + latitude + longitude（浏览器实际定位
          或账号自己的本机预设）；坐标缺失或为占位值（-1、0）时阻止
          提交，不做任何绕过
        - 图形验证码：服务端返回 "validate" 时抛 CaptchaRequired，
          由调用方让本人手动完成官方交互式验证码后携带 validate
          令牌重新提交
        """
        params = {
            "activeId": active_id,
            "uid": self.uid,
            "clientip": "",
            "useragent": "",
            # 非 位置签到 时 App 无 GPS 的占位坐标；位置签到会在下方
            # 校验并覆盖为用户自己的定位
            "latitude": "-1",
            "longitude": "-1",
            "appType": "15",
            "fid": self.fid,
            "name": name,
        }
        if course_id:
            # 手机 App 提交时携带 courseId，补齐提高真实性
            params["courseId"] = course_id
        if object_id:
            params["objectId"] = object_id
        if sign_code:
            # Current deployments use signCode; code is retained for older
            # gesture/check-in-code handlers.
            params["signCode"] = sign_code
            params["code"] = sign_code
        if validate:
            # 本人手动完成官方交互式验证码后得到的二次验证令牌，
            # 随本次提交一并上报（与官方页面 VALIDATE_CODE_STR 一致）
            params["validate"] = validate
        if address or latitude or longitude:
            # 位置签到 / 开启位置要求的签到。统一采用「带地图」的位置签到
            # 专用页格式：坐标走顶层 latitude/longitude/address/ifTiJiao，
            # 服务端按该格式读取真实坐标做距离校验。坐标用百度 BD09。
            if not (address and latitude and longitude):
                return False, "位置信息不完整（地址、纬度、经度缺一不可），已阻止提交"
            try:
                lat_value = float(latitude)
                lng_value = float(longitude)
            except (TypeError, ValueError):
                return False, "位置坐标格式无效，已阻止提交"
            if lat_value in (0.0, -1.0) or lng_value in (0.0, -1.0) \
                    or abs(lat_value) > 90 or abs(lng_value) > 180:
                return False, ("位置坐标为占位值或越界，请使用浏览器实际定位"
                               "或自己的本机预设后重试")
            params["address"] = address
            params["latitude"] = latitude
            params["longitude"] = longitude
            params["ifTiJiao"] = "1"
        response = self.session.get(STU_SIGN_AJAX, params=params,
                                    headers={"User-Agent": MOBILE_UA},
                                    timeout=self.client.timeout)
        # 转储请求参数与响应，便于失败追溯
        self.client._dump("signreq_%s%s.txt" % (active_id, tag),
                          json.dumps(params, ensure_ascii=False))
        self.client._dump("signresult_%s%s.txt" % (active_id, tag),
                          response.text or "")
        text = (response.text or "").strip()
        if text in {"success", "success2"}:
            # 提交接口称成功后，用签到结果接口二次确认（防假成功）
            if self.check_attend(active_id):
                return True, "签到成功（服务端已确认）"
            return True, "签到已提交（结果确认接口暂未返回已签到，可稍后复核）"
        if text == "validate" or text.startswith("validate_"):
            # 触发图形验证码：抛异常由上层转交本人手动完成官方
            # 交互式验证码，拿到 validate 令牌后重新提交
            raise CaptchaRequired(
                "签到要求图形验证码，请本人手动完成验证后自动重提交")
        if text.startswith("checkFace_") or "人脸" in text:
            return False, "需本地处理：签到要求人脸核验，请在本地学习通完成后重试"
        if text.startswith("errorLocation"):
            # 位置校验未通过（如手势/普通签到开启位置要求却未提交有效坐标）
            distance = self.parse_distance_error(text)
            if distance is not None:
                return False, ("距教师指定签到地点约 %d 米，超出签到范围；"
                               "请使用更接近签到点的位置后重试" % round(distance))
            return False, ("位置校验未通过（%s）。请获取当前设备定位或填写自己的"
                           "位置预设后重试" % text)
        distance = self.parse_distance_error(text)
        if distance is not None:
            return False, ("距教师指定签到地点约 %d 米，超出签到范围；"
                           "请使用更接近签到点的位置后重试" % round(distance))
        return False, text or "未知响应（HTTP %s）" % response.status_code
