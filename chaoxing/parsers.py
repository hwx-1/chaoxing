# -*- coding: utf-8 -*-
"""学习通各接口返回内容（HTML / JSON）的解析。

涉及的页面与接口：
- passport2.chaoxing.com/mooc/accountManage     账号信息页（HTML）
- mooc1-1.chaoxing.com/visit/courselistdata     课程列表（HTML）
- mooc1-api.chaoxing.com/mycourse/backclazzdata 课程列表（JSON，用于富化详情）
- mooc2-ans.chaoxing.com/mycourse/stu           课程首页（HTML，提取作业/考试入口）
- mooc1.chaoxing.com/mooc2/work/list            作业列表（HTML）
- mooc1.chaoxing.com/mooc2/exam/exam-list       考试列表（HTML）
- mobilelearn.chaoxing.com .../activelist       活动列表（JSON）
- mobilelearn.chaoxing.com .../getPPTActiveInfo 活动详情（JSON，签到类型）
"""

import re
from datetime import datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup

# 兜底：部分版本的课程列表 HTML 中以 course_{courseId}_{clazzId} 形式出现
_COURSE_PAIR_RE = re.compile(r"course_(\d+)_(\d+)")
# 课程首页中作业/考试入口链接（兜底正则，正常走 title="作业"/title="考试" 的 data-url）
# 新版作业入口带 mooc-ans 前缀：/mooc-ans/mooc2/work/list；单作业详情：/mooc-ans/mooc2/work/view
_WORK_URL_RE = re.compile(r"['\"]([^'\"\s<>]*mooc2/work/(?:list|view)\?[^'\"\s<>]+)")
# 新版考试入口：/exam-ans/exam/test/examcode/examlist；旧版：/exam/exam-list
_EXAM_URL_RE = re.compile(
    r"['\"]([^'\"\s<>]*(?:exam-ans/exam/test/examcode/examlist|exam/(?:exam-)?list)\?[^'\"\s<>]+)"
)

# 签到活动详情 otherId -> 签到类型
SIGN_TYPE_MAP = {2: "二维码签到", 3: "手势签到", 4: "位置签到", 5: "签到码签到"}
# 活动列表 status -> 签到状态（1=未签到 2=已签到）
SIGN_STATUS_MAP = {1: "未签到", 2: "已签到"}


def parse_account_manage(html):
    """解析账号管理页，提取 messageXxx 系列字段（姓名/手机号等）。"""
    result = {}
    for match in re.finditer(r'id="message(\w+)"\s+value="([^"]*)"', html):
        key, value = match.group(1), match.group(2)
        # messageName -> name，其余保留原名
        result["name" if key == "Name" else key[0].lower() + key[1:]] = value
    return result


def _attr(el, name):
    """读取元素属性（HTML 属性名会被解析器转为小写，需兼容两种写法）。"""
    return el.get(name) or el.get(name.lower()) or ""


def parse_course_list_html(html):
    """解析课程列表 HTML，返回 [{courseId, clazzId, cpi, name}]。"""
    soup = BeautifulSoup(html, "html.parser")
    courses, seen = [], set()
    for el in soup.select(".course.clearfix"):
        course_id = str(_attr(el, "courseId")).strip()
        clazz_id = str(_attr(el, "clazzId")).strip()
        if not course_id or not clazz_id:
            continue
        key = (course_id, clazz_id)
        if key in seen:
            continue
        seen.add(key)
        courses.append({
            "courseId": course_id,
            "clazzId": clazz_id,
            "cpi": str(_attr(el, "personId")).strip(),
            "name": _extract_course_name(el),
        })
    if not courses:
        # 兜底解析：course_{courseId}_{clazzId}
        for match in _COURSE_PAIR_RE.finditer(html):
            key = (match.group(1), match.group(2))
            if key not in seen:
                seen.add(key)
                courses.append({
                    "courseId": match.group(1),
                    "clazzId": match.group(2),
                    "cpi": "",
                    "name": "",
                })
    return courses


def _extract_course_name(el):
    """从课程卡片元素中提取课程名。"""
    for selector in ("h3 a", "h3", ".course-name", "a[title]"):
        node = el.select_one(selector)
        if node is None:
            continue
        text = node.get_text(strip=True)
        if text:
            return text
        title = node.get("title")
        if title:
            return title
    for node in el.find_all("a"):
        text = node.get_text(strip=True)
        if text:
            return text
    return ""


def parse_backclazzdata(data):
    """解析课程 JSON 接口，返回 {(courseId, clazzId): {name, teacher, image, school}}。"""
    result = {}
    for item in (data or {}).get("channelList") or []:
        try:
            course = item["content"]["course"]["data"][0]
        except (KeyError, IndexError, TypeError):
            continue
        course_id = str(course.get("id") or "")
        clazz_id = str(item.get("id") or "")
        if not course_id:
            continue
        result[(course_id, clazz_id)] = {
            "name": course.get("name") or "",
            "teacher": course.get("teacherfactor") or "",
            "image": course.get("imageurl") or "",
            "school": str(course.get("schoolcourse") or ""),
        }
    return result


def parse_course_page(html):
    """解析课程首页，返回 (作业列表URL, 考试列表URL)。

    课程首页导航中 title="作业" / title="考试" 的元素带有 data-url，
    指向带临时 enc 参数的作业/考试列表页。
    """
    soup = BeautifulSoup(html, "html.parser")
    work_url = _find_data_url(soup, "作业")
    exam_url = _find_data_url(soup, "考试")
    if not work_url:
        match = _WORK_URL_RE.search(html)
        if match:
            work_url = match.group(1)
    if not exam_url:
        match = _EXAM_URL_RE.search(html)
        if match:
            exam_url = match.group(1)
    return work_url, exam_url


def parse_course_context(html):
    """Extract navigation parameters injected by the student course page."""
    soup = BeautifulSoup(html, "html.parser")
    result = {}
    selectors = {
        "courseId": ("courseid", "courseId"),
        "clazzId": ("clazzid", "classid", "clazzId", "classId"),
        "cpi": ("cpi",),
        "enc": ("enc",),
        "ut": ("heardUt", "ut"),
    }
    for target, names in selectors.items():
        node = None
        for name in names:
            node = soup.find(id=name) or soup.find(attrs={"name": name})
            if node and node.get("value") not in (None, ""):
                break
        if node and node.get("value") not in (None, ""):
            result[target] = str(node.get("value")).strip()
    return result


def _find_data_url(soup, title):
    for el in soup.find_all(attrs={"title": title}):
        url = el.get("data-url")
        if url:
            return url
    return ""


def ensure_course_params(url, course):
    """给作业/考试列表 URL 补齐课程参数（缺失时才追加）。

    不同入口的参数命名风格不同：
    - examlist 入口（exam-ans/exam/test/examcode/examlist）用驼峰 courseId/classId
    - work/list 系列入口用小写 courseid/clazzid
    - 学生页面提供的 enc/ut 会原样带入，不能用其他课程的数据替代
    已有参数（不论大小写）不重复追加。
    """
    parts = urlsplit(url)
    params = dict(parse_qsl(parts.query))
    have = {key.lower() for key in params}
    camel_style = "examlist" in parts.path.lower()
    # (小写别名集合, 驼峰名, 小写名, 课程字段)
    spec = [
        (("courseid",), "courseId", "courseid", "courseId"),
        (("clazzid", "classid"), "classId", "clazzid", "clazzId"),
        (("cpi",), "cpi", "cpi", "cpi"),
        (("enc",), "enc", "enc", "enc"),
        (("ut",), "ut", "ut", "ut"),
    ]
    for aliases, camel_name, lower_name, source_key in spec:
        if any(name in have for name in aliases):
            continue
        value = course.get(source_key)
        if value:
            params[camel_name if camel_style else lower_name] = str(value)
    query = urlencode(params)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def parse_task_list_html(html, base_url=""):
    """解析作业/考试列表页（两者结构一致），返回 [{title, status, deadline, url}]。

    每个条目为一个 <li>：标题在 .overHidden2，状态在 .status，
    截止时间在 .time（如 class="time notOver"）；
    详情链接取 li 内指向 work/exam 的 <a href>（相对路径用 base_url 补全）。
    """
    soup = BeautifulSoup(html, "html.parser")
    items = []
    for li in soup.find_all("li"):
        status_el = li.find(class_="status")
        title_el = li.find(class_="overHidden2")
        if status_el is None or title_el is None:
            continue
        status_text = status_el.get_text(strip=True)
        title_text = title_el.get_text(strip=True)
        if not status_text and not title_text:
            continue
        time_el = li.find(class_="time")
        items.append({
            "title": title_text,
            "status": status_text,
            "deadline": time_el.get_text(strip=True) if time_el else "",
            "url": _extract_task_url(li, base_url),
        })
    return items


def _extract_task_url(li, base_url):
    """提取条目详情链接（作业 work/view、考试 exam 页），相对路径补全为绝对地址。"""
    for a in li.find_all("a"):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("javascript:", "#")):
            continue
        if "work/" in href or "exam" in href:
            return _absolute_url(href, base_url)
    return ""


def _absolute_url(href, base_url):
    if href.startswith(("http://", "https://")):
        return href
    if href.startswith("/") and base_url:
        parts = urlsplit(base_url)
        return urlunsplit((parts.scheme, parts.netloc, href, "", ""))
    return href


def normalize_activity(item):
    """归一化活动列表条目（不同版本字段名有差异）。"""
    def first(*keys):
        for key in keys:
            if item.get(key) not in (None, ""):
                return item[key]
        return ""

    return {
        "activeId": str(first("id", "activeId")),
        "name": str(first("nameOne", "name")),
        "otherId": item.get("otherId"),
        "status": item.get("status"),
        "startTime": item.get("startTime"),
        "endTime": item.get("endTime"),
    }


def is_sign_candidate(activity):
    """判断活动是否为签到类（otherId 为 0-5 的签到子类型，或名称包含“签到”）。"""
    other = activity.get("otherId")
    try:
        if other is not None and 0 <= int(other) <= 5:
            return True
    except (TypeError, ValueError):
        pass
    return "签到" in (activity.get("name") or "")


def classify_sign_type(detail):
    """根据活动详情（getPPTActiveInfo）判定签到类型。

    otherId: 0=普通(若 ifphoto=1 则拍照) 2=二维码 3=手势 4=位置 5=签到码
    """
    try:
        other = int(detail.get("otherId"))
    except (TypeError, ValueError):
        return "未知"
    if other == 0:
        try:
            if int(detail.get("ifphoto") or 0) == 1:
                return "拍照签到"
        except (TypeError, ValueError):
            pass
        return "普通签到"
    return SIGN_TYPE_MAP.get(other, "未知")


def sign_status_text(status):
    """活动列表 status 字段 -> 签到状态文本。"""
    try:
        return SIGN_STATUS_MAP.get(int(status), f"未知({status})")
    except (TypeError, ValueError):
        return "未知"


def fmt_ts(ts):
    """毫秒/秒级时间戳 -> 'YYYY-MM-DD HH:MM'，无法解析时原样返回。"""
    if ts in (None, ""):
        return ""
    try:
        value = int(ts)
    except (TypeError, ValueError):
        return str(ts)
    if value > 10 ** 12:  # 毫秒
        value //= 1000
    try:
        return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return str(ts)
