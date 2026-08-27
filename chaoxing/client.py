# -*- coding: utf-8 -*-
"""学习通(超星) Web 接口封装。

接口清单（均基于登录后的 Cookie 会话）：

======================================  ======  =============================================
功能                                    方法    地址
======================================  ======  =============================================
登录页预热                              GET     passport2.chaoxing.com/login
登录                                    POST    passport2.chaoxing.com/fanyalogin
学生信息                                GET     passport2.chaoxing.com/mooc/accountManage
课程列表(HTML)                          POST    mooc1-1.chaoxing.com/visit/courselistdata
课程详情富化(JSON)                      GET     mooc1-api.chaoxing.com/mycourse/backclazzdata
课程首页(取作业/考试入口)               GET     mooc2-ans.chaoxing.com/mycourse/stu
活动列表(签到等)                        GET     mobilelearn.chaoxing.com/v2/apis/active/student/activelist
活动详情(签到类型)                      GET     mobilelearn.chaoxing.com/v2/apis/active/getPPTActiveInfo
作业列表                                GET     课程首页解析出的 mooc-ans/mooc2/work/list 链接
考试列表                                GET     课程首页解析出的 exam-ans/.../examlist 链接
======================================  ======  =============================================
"""

import os
import re
import time
from datetime import datetime

import requests

from . import parsers
from .crypto import aes_encrypt, des_encrypt

DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

LOGIN_PAGE = "https://passport2.chaoxing.com/login"
FANYALOGIN = "https://passport2.chaoxing.com/fanyalogin"
ACCOUNT_MANAGE = "https://passport2.chaoxing.com/mooc/accountManage"
COURSE_LIST_HTML = "https://mooc1-1.chaoxing.com/visit/courselistdata"
COURSE_LIST_JSON = "https://mooc1-api.chaoxing.com/mycourse/backclazzdata"
COURSE_ENTRY = "https://mooc1-1.chaoxing.com/mooc-ans/visit/stucoursemiddle"
COURSE_PAGE = "https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu"
COURSE_PAGE_LEGACY = "https://mooc2-ans.chaoxing.com/mycourse/stu"
ACTIVE_LIST = "https://mobilelearn.chaoxing.com/v2/apis/active/student/activelist"
ACTIVE_INFO = "https://mobilelearn.chaoxing.com/v2/apis/active/getPPTActiveInfo"


class ChaoxingError(Exception):
    """学习通接口通用异常。"""


class LoginError(ChaoxingError):
    """登录失败。"""


class ChaoxingClient:
    """学习通 Web 会话客户端。"""

    def __init__(self, timeout=15, sleep=0.4, debug=False, debug_dir=".debug"):
        self.timeout = timeout
        self.sleep = sleep          # 相邻请求间隔（秒），避免触发限频
        self.debug = debug
        self.debug_dir = debug_dir
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": DEFAULT_UA,
            "Accept-Language": "zh-CN,zh;q=0.9",
        })

    # ------------------------------------------------------------------ 登录

    def login(self, phone, password):
        """账号密码登录。成功返回实际使用的加密方案（"aes" / "des"）。"""
        # 1. 预热登录页，获取基础 Cookie
        self.session.get(LOGIN_PAGE, params={
            "fid": "",
            "newversion": "true",
            "refer": "https://i.chaoxing.com",
        }, headers={"Referer": "https://i.chaoxing.com/"}, timeout=self.timeout)

        # 2. 先尝试 AES（当前 Web 端方案），失败回退 DES（历史兼容方案）
        last_message = ""
        for scheme in ("aes", "des"):
            if scheme == "aes":
                uname, pwd = aes_encrypt(phone), aes_encrypt(password)
            else:
                uname, pwd = phone, des_encrypt(password)
            response = self.session.post(FANYALOGIN, data={
                "fid": "-1",
                "uname": uname,
                "password": pwd,
                "refer": "https%3A%2F%2Fi.chaoxing.com",
                "t": "true",
                "forbidotherlogin": "0",
                "validate": "",
            }, headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Requested-With": "XMLHttpRequest",
                "Origin": "https://passport2.chaoxing.com",
                "Referer": "https://passport2.chaoxing.com/login",
            }, timeout=self.timeout)
            try:
                payload = response.json()
            except ValueError:
                last_message = "服务端返回了非 JSON 内容（HTTP %s）" % response.status_code
                continue
            if payload.get("status"):
                self._widen_cookies()
                return scheme
            last_message = payload.get("mes") or "用户名或密码错误"
        raise LoginError(
            "登录失败：%s。若提示需要验证码，可先在浏览器登录一次再运行本工具。" % last_message
        )

    def _widen_cookies(self):
        """将学习通 Cookie 扩展到 .chaoxing.com 全域，保证跨子域接口可用。"""
        for cookie in list(self.session.cookies):
            domain = cookie.domain or ""
            if "chaoxing.com" in domain:
                cookie.domain = ".chaoxing.com"
                cookie.domain_specified = True
                cookie.domain_initial_dot = True

    # ------------------------------------------------------------------ 学生信息

    def get_user_info(self):
        """获取学生信息（UID/fid 来自 Cookie，姓名等来自账号管理页）。"""
        info = {
            "uid": self.session.cookies.get("UID") or self.session.cookies.get("_uid") or "",
            "fid": self.session.cookies.get("fid") or "",
        }
        try:
            response = self.session.get(ACCOUNT_MANAGE, timeout=self.timeout)
            self._dump("account_manage.html", response.text)
            info.update(parsers.parse_account_manage(response.text))
        except requests.RequestException:
            pass  # 账号页失败不阻断主流程
        return info

    # ------------------------------------------------------------------ 课程

    def get_courses(self):
        """获取全部课程。主源为课程列表 HTML，backclazzdata JSON 做详情富化/兜底。"""
        courses = self._courses_from_html()
        enrich = self._backclazzdata_map()
        if not courses:
            # HTML 解析失败时，退回 JSON 接口构造课程列表（无 cpi，作业/考试流程降级）
            for (course_id, clazz_id), info in enrich.items():
                courses.append({
                    "courseId": course_id,
                    "clazzId": clazz_id,
                    "cpi": "",
                    "name": info.get("name", ""),
                })
        for course in courses:
            info = enrich.get((course["courseId"], course["clazzId"]))
            if info:
                if not course.get("name"):
                    course["name"] = info.get("name", "")
                course["teacher"] = info.get("teacher", "")
                course["school"] = info.get("school", "")
                course["image"] = info.get("image", "")
        return courses

    def _courses_from_html(self):
        response = self.session.post(COURSE_LIST_HTML, data={
            "courseType": "1",
            "courseFolderId": "0",
            "courseFolderSize": "0",
        }, headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Referer": "https://i.chaoxing.com/",
        }, timeout=self.timeout)
        self._dump("courselistdata.html", response.text)
        return parsers.parse_course_list_html(response.text)

    def _backclazzdata_map(self):
        """best-effort 拉取课程 JSON，用于教师/学校/封面等详情富化。"""
        for method in ("get", "post"):
            try:
                if method == "get":
                    response = self.session.get(
                        COURSE_LIST_JSON, params={"view": "json"}, timeout=self.timeout)
                else:
                    response = self.session.post(
                        COURSE_LIST_JSON, data={"view": "json"}, timeout=self.timeout)
                data = response.json()
            except (requests.RequestException, ValueError):
                continue
            if isinstance(data, dict) and "channelList" in data:
                self._dump("backclazzdata.json", response.text)
                return parsers.parse_backclazzdata(data)
        return {}

    # ------------------------------------------------------------------ 活动 / 签到

    def get_activities(self, course_id, class_id):
        """获取课程活动列表（签到/作业/考试等活动，含进行状态）。"""
        for attempt in range(2):
            response = self.session.get(ACTIVE_LIST, params={
                "fid": "0",
                "courseId": course_id,
                "classId": class_id,
                "_": int(time.time() * 1000),
            }, timeout=self.timeout)
            try:
                data = response.json()
            except ValueError:
                raise ChaoxingError("活动列表返回非 JSON（HTTP %s）" % response.status_code)
            if data.get("data") is not None:
                active_list = (data.get("data") or {}).get("activeList") or []
                return [parsers.normalize_activity(item) for item in active_list]
            # data 为 null 通常是请求频繁，稍候重试一次
            time.sleep(1.5)
        return []

    def get_sign_detail(self, active_id):
        """获取活动详情（签到类型的权威来源）。"""
        response = self.session.get(ACTIVE_INFO, params={"activeId": active_id},
                                    timeout=self.timeout)
        try:
            return response.json().get("data") or {}
        except ValueError:
            return {}

    def _collect_signs(self, activities, max_detail):
        """从活动列表中筛选签到活动，逐个获取详情（类型/签到人数/进行状态）。"""
        candidates = [a for a in activities if parsers.is_sign_candidate(a)]
        candidates.sort(key=lambda a: _ts_value(a.get("startTime")), reverse=True)
        now_ms = int(time.time() * 1000)
        signs = []
        for activity in candidates[:max_detail]:
            detail = {}
            if activity.get("activeId"):
                try:
                    detail = self.get_sign_detail(activity["activeId"]) or {}
                except requests.RequestException:
                    detail = {}
                time.sleep(self.sleep)
            start = _ts_value(activity.get("startTime"))
            end = _ts_value(activity.get("endTime"))
            ongoing = (not start or start <= now_ms + 60_000) and \
                      (not end or end >= now_ms - 60_000)
            signs.append({
                "activeId": activity.get("activeId", ""),
                "name": activity.get("name", ""),
                "signType": parsers.classify_sign_type(detail),
                "signStatus": parsers.sign_status_text(activity.get("status")),
                "startTime": parsers.fmt_ts(activity.get("startTime")),
                "endTime": parsers.fmt_ts(activity.get("endTime")),
                "signedCount": detail.get("alreadySignCount", ""),
                "totalCount": detail.get("totalSignCount", ""),
                "ongoing": ongoing,
            })
        return signs

    def get_course_signs(self, course_id, class_id, max_detail=20):
        """课程全部签到活动（含已结束），含签到人数详情。"""
        activities = self.get_activities(course_id, class_id)
        return self._collect_signs(activities, max_detail)

    def get_ongoing_signs(self, course_id, class_id):
        """获取当前正在进行的签到活动（逐个取详情判定签到类型）。

        判定「正在签到」：活动为签到类、状态为未签到，且当前时间落在
        [startTime, endTime] 区间内（缺失的时间边界不限制，留 1 分钟容差）。
        """
        now_ms = int(time.time() * 1000)
        activities = self.get_activities(course_id, class_id)
        ongoing = []
        for activity in activities:
            if not parsers.is_sign_candidate(activity):
                continue
            if parsers.sign_status_text(activity.get("status")) != "未签到":
                continue
            start = _ts_value(activity.get("startTime"))
            end = _ts_value(activity.get("endTime"))
            if start and start > now_ms + 60_000:
                continue  # 尚未开始
            if end and end < now_ms - 60_000:
                continue  # 已结束
            ongoing.append(activity)

        signs = []
        for activity in ongoing:
            detail = {}
            if activity.get("activeId"):
                try:
                    detail = self.get_sign_detail(activity["activeId"]) or {}
                except requests.RequestException:
                    detail = {}
                time.sleep(self.sleep)
            signs.append({
                "activeId": activity.get("activeId", ""),
                "name": activity.get("name", ""),
                "signType": parsers.classify_sign_type(detail),
                "signStatus": parsers.sign_status_text(activity.get("status")),
                "startTime": parsers.fmt_ts(activity.get("startTime")),
                "endTime": parsers.fmt_ts(activity.get("endTime")),
                "signedCount": detail.get("alreadySignCount", ""),
                "totalCount": detail.get("totalSignCount", ""),
                "ongoing": True,
            })
        return signs

    # ------------------------------------------------------------------ 作业 / 考试

    def get_course_tasks(self, course, want_work=True, want_exam=True):
        """获取单门课程的作业与考试列表，返回 (作业, 考试, 错误列表)。

        :param want_work / want_exam: 按需抓取，未选中的部分不发请求，
            供 Web 端「作业」「考试」分类各自独立抓取使用。
        """
        response, work_url, exam_url = self._get_course_task_page(course)
        self._dump("course_%s.html" % course["courseId"], response.text)
        navigation_course = dict(course)
        navigation_course.update(parsers.parse_course_context(response.text))
        navigation_course.setdefault("ut", "s")
        homeworks, exams, errors = [], [], []

        if want_work:
            if work_url:
                url = parsers.ensure_course_params(work_url, navigation_course)
                work_response = self.session.get(url, timeout=self.timeout)
                if work_response.status_code != 200:
                    raise ChaoxingError("作业列表 HTTP %s" % work_response.status_code)
                self._dump("work_%s.html" % course["courseId"], work_response.text)
                homeworks = parsers.parse_task_list_html(
                    work_response.text, str(work_response.url))
                time.sleep(self.sleep)
            else:
                errors.append("课程首页未找到作业入口（页面结构可能已调整）")

        if want_exam:
            if exam_url:
                url = parsers.ensure_course_params(exam_url, navigation_course)
                url = self._patch_fid(url)
                exam_response = self.session.get(url, timeout=self.timeout)
                if exam_response.status_code != 200:
                    raise ChaoxingError("考试列表 HTTP %s" % exam_response.status_code)
                self._dump("exam_%s.html" % course["courseId"], exam_response.text)
                exams = parsers.parse_task_list_html(
                    exam_response.text, str(exam_response.url))
                time.sleep(self.sleep)
            else:
                errors.append("课程首页未找到考试入口（页面结构可能已调整）")

        return homeworks, exams, errors

    def _get_course_task_page(self, course):
        """Open a course through its real student entry before reading nav URLs.

        The direct ``mycourse/stu`` URL now returns an HTTP-200 “invalid
        parameter” page for some accounts because it lacks navigation state.
        ``stucoursemiddle`` is the same entry used by the course card and
        establishes that state.  Direct URLs remain as compatibility fallbacks.
        """
        common = {
            "courseid": course["courseId"],
            "clazzid": course["clazzId"],
            "cpi": course.get("cpi", ""),
        }
        candidates = [
            (COURSE_ENTRY, dict(common, vc="1", ismooc2="1", v="2")),
            (COURSE_PAGE, dict(common, pageHeader="8", v="2")),
            (COURSE_PAGE_LEGACY, dict(common, pageHeader="8")),
        ]
        last_response = None
        statuses = []
        for url, params in candidates:
            response = self.session.get(
                url, params=params,
                headers={"Referer": "https://i.chaoxing.com/"},
                timeout=self.timeout)
            last_response = response
            statuses.append(str(response.status_code))
            if response.status_code != 200:
                continue
            work_url, exam_url = parsers.parse_course_page(response.text)
            if work_url or exam_url:
                return response, work_url, exam_url
        if last_response is None:
            raise ChaoxingError("课程入口请求未执行")
        if "请重新登录" in last_response.text:
            raise ChaoxingError("登录状态已失效，请重新登录")
        if all(status != "200" for status in statuses):
            raise ChaoxingError("课程入口 HTTP %s" % "/".join(statuses))
        return last_response, "", ""

    def _patch_fid(self, url):
        """考试列表 URL 的 fid 为空时，用会话 Cookie 中的学校 fid 补全。"""
        fid = self.session.cookies.get("fid") or ""
        if not fid or "examlist" not in url:
            return url
        # 保留原分隔符（& 或行尾），避免 fid=xxx 后丢失参数边界
        return re.sub(r"(fid=)(&|$)", r"\g<1>" + fid + r"\g<2>", url)

    # ------------------------------------------------------------------ 汇总抓取

    def fetch_all(self, fetch_sign=True, fetch_homework=True, fetch_exam=True,
                  course_filter=None, max_sign_detail=20, progress=None):
        """抓取学生信息 + 全部课程 + 每门课的签到/作业/考试。

        :param course_filter: 课程名关键词（逗号分隔，包含即命中），None 为全部
        :param progress: 进度回调 progress(done, total, course)
        """
        report = {
            "fetchedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "student": self.get_user_info(),
            "courses": [],
        }
        courses = self.get_courses()
        if course_filter:
            keywords = [k.strip() for k in course_filter.split(",") if k.strip()]
            courses = [c for c in courses
                       if any(k in (c.get("name") or "") for k in keywords)]

        for index, course in enumerate(courses):
            entry = dict(course)
            entry["url"] = ("%s?courseid=%s&clazzid=%s&cpi=%s"
                            % (COURSE_PAGE, course["courseId"],
                               course["clazzId"], course.get("cpi", "")))
            errors = []

            if fetch_sign:
                try:
                    activities = self.get_activities(course["courseId"], course["clazzId"])
                    time.sleep(self.sleep)
                    entry["signs"] = self._collect_signs(activities, max_sign_detail)
                except (ChaoxingError, requests.RequestException) as exc:
                    entry["signs"] = []
                    errors.append("签到获取失败：%s" % exc)

            if fetch_homework or fetch_exam:
                try:
                    homeworks, exams, task_errors = self.get_course_tasks(course)
                    if fetch_homework:
                        entry["homeworks"] = homeworks
                    if fetch_exam:
                        entry["exams"] = exams
                    errors.extend(task_errors)
                except (ChaoxingError, requests.RequestException) as exc:
                    if fetch_homework:
                        entry["homeworks"] = []
                    if fetch_exam:
                        entry["exams"] = []
                    errors.append("作业/考试获取失败：%s" % exc)

            entry["errors"] = errors
            report["courses"].append(entry)
            if progress:
                progress(index + 1, len(courses), course)
            time.sleep(self.sleep)
        return report

    # ------------------------------------------------------------------ 调试

    def _dump(self, name, content):
        if not self.debug:
            return
        os.makedirs(self.debug_dir, exist_ok=True)
        path = os.path.join(self.debug_dir, name)
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(content)
        except OSError:
            pass


def _ts_value(ts):
    try:
        return int(ts)
    except (TypeError, ValueError):
        return 0
