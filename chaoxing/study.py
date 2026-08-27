# -*- coding: utf-8 -*-
"""学习通章节自动化学习引擎。

实现原理（基于学习通 Web 端真实行为，参考公开逆向资料）：

1. 章节树（知识点列表）：
   i.chaoxing.com/base 提取 s 参数
   → mooc1-1.chaoxing.com/visit/interaction?s=... 预热 Cookie
   → mooc1-1.chaoxing.com/mooc-ans/visit/stucoursemiddle 提取 stuenc
   → mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse 返回章节页，
     其中 div.chapter_item 即各知识点（id 含 knowledgeId，
     文本含"待完成任务点"表示未完成）；
2. 任务点（attachments）：
   mooc-ans/mycourse/studentstudyAjax 提取 v 参数
   → ananas/ueditor/ueditor.parse.js?v=... 换取最终 v
   → mooc-ans/knowledge/cards 返回页面，内含多段 mArg JSON，
     其中 attachments 为任务点列表（video / workid 等），
     userid 亦在该响应中；
3. 视频播放：
   ananas/status/{objectid} 获取 dtoken；
   向 multimedia/log/a/{cpi}/{dtoken}/{clazzId} 上报进度，enc 签名为
   md5([clazzid][userid][jobid][objectid][playingTime*1000]
       [d_yHJ!$pdA~5][duration*1000][clipTime])
   （旧版签名为 ...d_c_c 后缀，未通过时自动回退重试）；
4. 章节测验：doHomeWorkNew 抓取题目 → AI 生成答案 → addStudentWorkNew 提交。

注意：接口形态可能随学习通改版变化；倍速过高可能触发平台风控，建议不超过 4x。
"""

import hashlib
import datetime
import json
import os
import random
import re
import time
import urllib.parse

import requests
from bs4 import BeautifulSoup

BASE_PAGE = "https://i.chaoxing.com/base"
INTERACTION = "https://mooc1-1.chaoxing.com/visit/interaction"
STUCOURSE_MIDDLE = "https://mooc1-1.chaoxing.com/mooc-ans/visit/stucoursemiddle"
STUDENTCOURSE = "https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse"
STUDYSTUDY_AJAX = "https://mooc1.chaoxing.com/mooc-ans/mycourse/studentstudyAjax"
UEDITOR_PARSE = "https://mooc1.chaoxing.com/ananas/ueditor/ueditor.parse.js"
CARDS_URL = "https://mooc1.chaoxing.com/mooc-ans/knowledge/cards"
ANANAS_STATUS = "https://mooc1.chaoxing.com/ananas/status"
JOB_DOCUMENT_URL = "https://mooc1.chaoxing.com/mooc-ans/job/document"
AC_MARK_URL = "https://data-xxt.aichaoxing.com/analysis/ac_mark"
DOC_ENC_KEY = "NrRzLDpWB2JkeodIVAn4"
MULTIMEDIA_LOG = "https://mooc1.chaoxing.com/mooc-ans/multimedia/log"
QUIZ_PAGE_URL = "https://mooc1.chaoxing.com/work/doHomeWorkNew"
QUIZ_SUBMIT_URL = "https://mooc1.chaoxing.com/work/addStudentWorkNew"

# 各类提取正则（与参考实现保持一致的宽松匹配）
RE_S = re.compile(r"\?s=(.*?)'")
RE_STUENC = re.compile(r'<input[^>]*id="enc"[^>]*value="([^"]*)"')
RE_V1 = re.compile(r"v=(.*?)&")
RE_V2 = re.compile(r"modules/video/index-review\.html\?v=(.*?)\"")
RE_USERID = re.compile(r'"userid"\s*:\s*"(.*?)"')
RE_MARG = re.compile(r"mArg\s*=\s*(\{.*?\})\s*;", re.S)
RE_NUMBER = re.compile(r"(\d+)")

# 判断题常见选项文案（用于题型识别）
_JUDGE_MARKS = {"正确", "错误", "对", "错", "√", "×", "✓", "✗", "true", "false"}


class StudyError(Exception):
    """章节学习流程异常。"""


class StudyStopped(StudyError):
    """用户主动停止章节学习，不计作远端协议错误。"""


DEBUG_DIR = ".debug"


def _dump(name, content):
    """无条件转储调试页面（章节链路排查用）。"""
    try:
        os.makedirs(DEBUG_DIR, exist_ok=True)
        with open(os.path.join(DEBUG_DIR, name), "w", encoding="utf-8") as handle:
            handle.write(content)
    except OSError:
        pass


def _property(attachment):
    """attachment.property 可能是 dict 或 JSON 字符串，统一为 dict。"""
    prop = attachment.get("property")
    if isinstance(prop, str):
        try:
            prop = json.loads(prop)
        except ValueError:
            prop = {}
    return prop or {}


def _detect_type(options, input_type):
    """识别题型：judge / multiple / single。"""
    texts = {(opt or "").strip().lower() for opt in options}
    if len(options) == 2 and texts <= _JUDGE_MARKS:
        return "judge"
    return "multiple" if input_type == "checkbox" else "single"


def _extract_balanced_json(text):
    """从 mArg = {...}; 中提取 JSON（括号配平，避免内容分号截断）。"""
    results = []
    for match in re.finditer(r"mArg\s*=\s*", text):
        start = text.find("{", match.end() - 1)
        if start < 0:
            continue
        depth, in_string, escape = 0, False, False
        for index in range(start, len(text)):
            char = text[index]
            if in_string:
                if escape:
                    escape = False
                elif char == "\\":
                    escape = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    results.append(text[start:index + 1])
                    break
    return results


def video_enc(clazzid, userid, jobid, objectid, playing_time, duration, clip_time):
    """新版视频进度签名：d_yHJ!$pdA~5 盐值夹在中间。"""
    raw = "[%s][%s][%s][%s][%d][%s][%d][%s]" % (
        clazzid, userid, jobid or "", objectid,
        playing_time * 1000, "d_yHJ!$pdA~5", duration * 1000, clip_time)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def video_enc_legacy(clazzid, userid, jobid, objectid, playing_time, duration, clip_time):
    """旧版视频进度签名：d_c_c 后缀。"""
    raw = "[%s][%s][%s][%s][%d][%d][%s]d_c_c" % (
        clazzid, userid, jobid, objectid,
        playing_time * 1000, duration * 1000, clip_time)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


class StudyEngine:
    """章节自动化引擎：章节树 → 任务点 → 视频(倍速上报) / 测验(AI 答题)。"""

    def __init__(self, client, on_event=None):
        self.client = client          # ChaoxingClient：复用登录会话与限频间隔
        self.on_event = on_event or (lambda event: None)

    def emit(self, event_type, **payload):
        payload["type"] = event_type
        self.on_event(payload)

    # -------------------------------------------------------------- 章节树

    def get_chapters(self, course):
        """获取课程章节（知识点）列表 [{knowledgeId, name, finished}]。

        链路：base(取s) → interaction(预热) → stucoursemiddle(取stuenc)
              → studentcourse(章节页)。
        """
        # 1. base 页提取 s 参数（跳转用的会话标识）
        response = self.client.session.get(
            BASE_PAGE, params={"t": int(time.time() * 1000)},
            timeout=self.client.timeout)
        _dump("base.html", response.text)
        match = RE_S.search(response.text)
        if not match:
            raise StudyError("base 页未提取到 s 参数（登录态可能已失效）")
        s_value = match.group(1)

        # 2. interaction 预热（获取学习空间 Cookie）
        response = self.client.session.get(
            INTERACTION, params={"s": s_value},
            headers={"Referer": "https://i.chaoxing.com/"},
            timeout=self.client.timeout)
        _dump("interaction.html", response.text)

        # 3. stucoursemiddle 提取 stuenc
        response = self.client.session.get(STUCOURSE_MIDDLE, params={
            "courseid": course["courseId"],
            "clazzid": course["clazzId"],
            "vc": "1",
            "cpi": course.get("cpi", ""),
            "ismooc2": "1",
            "v": "2",
        }, timeout=self.client.timeout)
        _dump("stucoursemiddle_%s.html" % course["courseId"], response.text)
        match = RE_STUENC.search(response.text)
        if not match:
            raise StudyError("stucoursemiddle 未提取到 enc 参数（页面结构可能已调整）")
        stuenc = match.group(1)

        # 4. studentcourse 返回章节页
        response = self.client.session.get(STUDENTCOURSE, params={
            "courseid": course["courseId"],
            "clazzid": course["clazzId"],
            "cpi": course.get("cpi", ""),
            "ut": "s",
            "t": int(time.time() * 1000),
            "stuenc": stuenc,
        }, timeout=self.client.timeout)
        _dump("studentcourse_%s.html" % course["courseId"], response.text)
        chapters = self._parse_chapters(response.text)
        if not chapters:
            raise StudyError("章节页未解析到任何知识点（页面结构可能已调整）")
        return chapters

    def _parse_chapters(self, html):
        """解析 studentcourse 章节页的 div.chapter_item 列表。"""
        soup = BeautifulSoup(html, "html.parser")
        chapters = []
        for item in soup.find_all("div", class_="chapter_item"):
            item_id = item.get("id") or ""
            numbers = RE_NUMBER.findall(item_id)
            if not numbers:
                continue   # 无 id 的是章（chapter_unit 容器），跳过
            # 名称：新版在 .clicktitle（编号+标题），旧版在 .chapter_name
            name = ""
            title_el = item.select_one(".clicktitle") or item.select_one(".chapter_name") \
                or item.select_one(".chapter_text")
            if title_el is not None:
                name = (title_el.get("title") or title_el.get_text(" ", strip=True) or "").strip()
            if not name:
                name = (item.get("title") or "").strip()
            # 完成状态：icon_yiwanc=已完成 / 文本"已完成" / 无"待完成任务点"
            item_classes = " ".join(item.get("class") or [])
            state_el = item.select_one(".catalog_state") or item.select_one(".catalog_task")
            state_classes = " ".join((state_el.get("class") or [])) if state_el else ""
            finished = ("icon_yiwanc" in item_classes or "icon_yiwanc" in state_classes
                        or "已完成" in (state_el.get_text() if state_el else "")
                        or "待完成任务点" not in item.get_text())
            chapters.append({
                "knowledgeId": numbers[0],
                "num": 0,   # cards 接口固定用 num=0（返回该知识点全部任务点）
                "name": name or "知识点 %d" % (len(chapters) + 1),
                "finished": finished,
            })
        # 兜底：兼容带 knowlId 属性的旧版页面结构
        if not chapters:
            for el in soup.find_all(lambda tag: tag.has_attr("knowlid")):
                knowledge_id = (el.get("knowlid") or "").strip()
                if not knowledge_id:
                    continue
                name_el = el.select_one(".posCatalog_name")
                classes = el.get("class") or []
                chapters.append({
                    "knowledgeId": knowledge_id,
                    "num": len(chapters),
                    "name": (name_el.get("title") if name_el else "") or "章节 %d" % (len(chapters) + 1),
                    "finished": any("finish" in c.lower() for c in classes),
                })
        return chapters

    # -------------------------------------------------------------- 任务点

    def get_chapter_cards(self, course, chapter):
        """获取知识点任务点，返回 (attachments, userid)。

        链路：studentstudyAjax(取v1) → ueditor.parse.js(换最终v) → cards(取mArg)。
        最终 v 存入 self._last_v，供视频/文档接口构造 Referer。
        """
        # 1. studentstudyAjax 提取 v1
        response = self.client.session.get(STUDYSTUDY_AJAX, params={
            "courseId": course["courseId"],
            "clazzid": course["clazzId"],
            "chapterId": chapter["knowledgeId"],
            "cpi": "0",
            "verificationcode": "",
            "mooc2": "1",
            "microTopicId": "0",
            "editorPreview": "0",
        }, timeout=self.client.timeout)
        match = RE_V1.search(response.text)
        if not match:
            raise StudyError("studentstudyAjax 未提取到 v 参数")
        v1 = match.group(1)

        # 2. ueditor.parse.js 换取最终 v
        response = self.client.session.get(
            UEDITOR_PARSE, params={"v": v1}, timeout=self.client.timeout)
        match = RE_V2.search(response.text)
        final_v = match.group(1) if match else v1
        self._last_v = final_v   # ananas 接口 Referer 需要

        # 3. cards 获取任务点
        response = self.client.session.get(CARDS_URL, params={
            "clazzid": course["clazzId"],
            "courseid": course["courseId"],
            "knowledgeid": chapter["knowledgeId"],
            "num": str(chapter.get("num", 0)),
            "ut": "s",
            "cpi": course.get("cpi", ""),
            "v": final_v,
            "mooc2": "1",
            "isMicroCourse": "false",
            "editorPreview": "0",
        }, timeout=self.client.timeout)
        self.client._dump("cards_%s_%s.html" % (course["courseId"],
                                                chapter["knowledgeId"]), response.text)
        _dump("cards_%s_%s.html" % (course["courseId"], chapter["knowledgeId"]),
              response.text)

        user_match = RE_USERID.search(response.text)
        userid = user_match.group(1) if user_match else ""

        # ext 参数（文档 ac_mark 埋点需要，_from = xxx; 形式在页面里）
        ext_match = re.search(r"_from\s*=\s*['\"]([^'\"]+)['\"]", response.text)
        if ext_match:
            self._last_ext = ext_match.group(1)

        # 从 otherInfo 提取 cpi（视频上报 URL 路径必需；course 数据里可能为空）
        cpi_match = re.search(r"cpi[_=](\d+)", response.text)
        if cpi_match:
            self._last_cpi = cpi_match.group(1)

        attachments = []
        for index, raw in enumerate(_extract_balanced_json(response.text)):
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            # 含 attachments 的 mArg 才是任务点数据（通常是第二段）
            if isinstance(data.get("attachments"), list):
                attachments = data["attachments"]
                if not userid:
                    user_match = RE_USERID.search(raw)
                    if user_match:
                        userid = user_match.group(1)
                break   # 取第一段含 attachments 的即可
        if not attachments:
            # 兜底：老正则（mArg = {...}; 非贪婪）
            for raw in RE_MARG.findall(response.text):
                try:
                    data = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(data.get("attachments"), list):
                    attachments = data["attachments"]
                    break
        if not userid:
            userid = self.client.session.cookies.get("UID") or ""
        return attachments, userid

    # -------------------------------------------------------------- 视频

    def _ananas_status(self, object_id):
        """ananas 状态接口：视频返回 dtoken，文档返回 jtoken（须带 Referer）。"""
        fid = self.client.session.cookies.get("fid") or ""
        v = getattr(self, "_last_v", "")
        referer = ("https://mooc1.chaoxing.com/ananas/modules/video/index.html?v=%s" % v
                   if v else "https://mooc1.chaoxing.com/")
        try:
            response = self.client.session.get(
                "%s/%s" % (ANANAS_STATUS, object_id), params={
                    "k": fid,
                    "flag": "normal",
                    "ro": "0",
                    "_dc": int(time.time() * 1000),
                }, headers={"Referer": referer}, timeout=self.client.timeout)
            _dump("ananas_%s.json" % object_id, response.text[:4000])
            data = response.json()
            return data if isinstance(data, dict) else {}
        except (requests.RequestException, ValueError, AttributeError) as exc:
            _dump("ananas_%s.err" % object_id, "%s\n%s" % (exc, getattr(response, "text", "")[:500]))
            return {}

    def _get_dtoken(self, object_id):
        return self._ananas_status(object_id).get("dtoken") or ""

    def watch_video(self, course, attachment, userid="", speed=1.0, tick=30,
                    stop_check=None, on_progress=None, review=False):
        """模拟倍速播放视频并定期上报进度。

        :param speed: 倍速（0.1~16），每 tick 秒真实时间上报 tick*speed 秒进度
        :param tick: 上报间隔（真实秒数）
        :param review: 复习模式——已完成的视频也从 0 重新完整播放（不因
                       isPassed 提前结束）
        :return: (是否通过, 视频总秒数, 已上报秒数)
        """
        prop = _property(attachment)
        object_id = str(attachment.get("objectId") or prop.get("objectid") or "")
        job_id = str(attachment.get("jobid") or prop.get("jobid")
                     or prop.get("_jobid") or "")
        duration = int(float(attachment.get("attDuration") or prop.get("duration") or 0))
        if not object_id or not job_id:
            raise StudyError("视频任务点缺少 objectid/jobid 参数")
        if duration <= 0:
            raise StudyError("无法获取视频时长")

        other_info = str(attachment.get("otherInfo") or prop.get("otherinfo") or "")
        other_info = other_info.split("&", 1)[0]   # 参考实现：截断 & 之前
        userid = userid or self.client.session.cookies.get("UID") or ""
        dtoken = self._get_dtoken(object_id)
        if not dtoken:
            raise StudyError("未获取到 dtoken（视频状态接口异常）")

        clip_time = "0_%d" % duration
        # cpi 优先取 cards otherInfo 里的（course 缓存里可能为空，会导致 URL 404）
        cpi = getattr(self, "_last_cpi", "") or str(course.get("cpi") or "")
        # 上报 URL 只有两段：/a/{cpi}/{dtoken}（多拼 clazzId 会 404）
        log_url = "%s/a/%s/%s" % (MULTIMEDIA_LOG, cpi, dtoken)
        step = max(1, int(round(tick * speed)))     # 每次上报的进度增量
        max_reports = duration // step + 8           # 上报次数安全阀

        for scheme in ("new", "legacy"):
            played = 0
            passed = False
            for _ in range(max_reports):
                if stop_check and stop_check():
                    raise StudyStopped("视频播放已停止")
                played = min(played + step, duration)
                if scheme == "new":
                    enc = video_enc(course["clazzId"], userid, job_id, object_id,
                                    played, duration, clip_time)
                else:
                    enc = video_enc_legacy(course["clazzId"], userid, job_id, object_id,
                                           played, duration, clip_time)
                response = self.client.session.get(log_url, params={
                    "clazzId": course["clazzId"],
                    "playingTime": played,
                    "duration": duration,
                    "clipTime": clip_time,
                    "objectId": object_id,
                    "otherInfo": other_info,
                    "courseId": course["courseId"],
                    "jobid": job_id,
                    "userid": userid,
                    "isdrag": "0",
                    "view": "pc",
                    "enc": enc,
                    "rt": "0.9",
                    "dtype": "Video",
                }, timeout=self.client.timeout)
                try:
                    result = response.json()
                except ValueError:
                    _dump("video_log_%s.err" % object_id,
                          "HTTP %s\n%s" % (response.status_code, response.text[:500]))
                    raise StudyError("进度上报返回非 JSON（HTTP %s）" % response.status_code)
                _dump("video_log_%s.json" % object_id,
                      json.dumps(result, ensure_ascii=False)[:2000])
                if on_progress:
                    on_progress(played, duration)
                # 复习模式：即使已通过也从 0 完整重看，不提前返回
                if result.get("isPassed") and not review:
                    return True, duration, played
                if played >= duration:
                    time.sleep(self.client.sleep)
                    passed = True if review else bool(result.get("isPassed"))
                    break
                self._sleep_interruptible(tick, stop_check)
            if passed:
                return True, duration, played
            # 新版签名未通过（可能服务端为旧版校验），回退旧版签名重试一轮
        return False, duration, played

    def _sleep_interruptible(self, seconds, stop_check):
        """可中断的等待（每秒检查一次停止标志，避免停止响应过慢）。"""
        deadline = time.time() + seconds
        while time.time() < deadline:
            if stop_check and stop_check():
                return
            time.sleep(min(1, max(0.05, deadline - time.time())))

    # -------------------------------------------------------------- 文档 / PPT

    def read_document(self, course, attachment, chapter, userid="",
                      stop_check=None):
        """阅读文档/PPT 任务点（type=document，含 .pptx/.pdf/.doc 等）。

        链路：逐页 data-xxt ac_mark（模拟翻页埋点）→ mooc-ans/job/document
        （jtoken 上报完成）。返回 (是否成功, 消息)。
        """
        prop = _property(attachment)
        object_id = str(attachment.get("objectId") or prop.get("objectid") or "")
        job_id = str(attachment.get("jobid") or prop.get("jobid")
                     or prop.get("_jobid") or "")
        jtoken = str(attachment.get("jtoken") or "")
        if not job_id or not jtoken:
            return False, "文档任务点缺少 jobid/jtoken 参数"
        title = prop.get("name") or prop.get("title") or "未命名文档"
        userid = str(userid or "")

        # 页数：cards property 里有 pagenum；缺失时查 ananas/status
        pagenum = int(prop.get("pagenum") or 0)
        if pagenum <= 0 and object_id:
            pagenum = int(self._ananas_status(object_id).get("pagenum") or 0)
        if pagenum <= 0:
            pagenum = 1
        # wc = len("1 2 ... n")（页码串长度）
        wc = len(" ".join(str(i) for i in range(1, pagenum + 1)))
        ext = getattr(self, "_last_ext", "")

        for i in range(pagenum):
            if stop_check and stop_check():
                raise StudyStopped("文档阅读已停止")
            # 翻页进度推送（供前端进度条实时刷新）
            self.emit("doc_progress", name=title, page=i + 1, total=pagenum)
            h = min(300 * i, 300 * pagenum)
            d = {
                "r": object_id, "t": "doc", "l": 1, "f": 4,
                "p": 1, "tp": 1, "wc": wc, "ic": pagenum,
                "v": 2, "s": 2, "h": h, "ext": ext,
            }
            t_str = datetime.datetime.now().strftime("%Y%m%d%H%M%S%f")[:-3]
            d_str = json.dumps(d, separators=(",", ":"), ensure_ascii=False)
            full = urllib.parse.quote(d_str + "readPoint" + t_str + userid)
            ppt_enc = hashlib.md5((full + DOC_ENC_KEY).encode("utf-8")).hexdigest()
            try:
                self.client.session.get(AC_MARK_URL, params={
                    "f": "readPoint", "u": userid, "d": d_str,
                    "t": t_str, "enc": ppt_enc,
                }, timeout=self.client.timeout)
            except requests.RequestException:
                pass   # 埋点失败不阻断主流程
            self._sleep_interruptible(random.uniform(0.5, 1.5), stop_check)

        if stop_check and stop_check():
            raise StudyStopped("文档阅读已停止")

        response = self.client.session.get(JOB_DOCUMENT_URL, params={
            "jobid": job_id,
            "knowledgeid": chapter["knowledgeId"],
            "courseid": course["courseId"],
            "clazzid": course["clazzId"],
            "jtoken": jtoken,
            "checkMicroTopic": "true",
            "microTopicId": "undefined",
            "_dc": int(time.time() * 1000),
        }, timeout=self.client.timeout)
        _dump("jobdoc_%s.txt" % job_id, response.text[:2000])
        try:
            result = response.json()
            ok = bool(result.get("status") is True or result.get("ok"))
            return ok, "服务端返回：%s" % json.dumps(result, ensure_ascii=False)[:120]
        except ValueError:
            if response.status_code == 200:
                return True, "提交完成（HTTP 200）"
            return False, "阅读上报返回非 JSON（HTTP %s）" % response.status_code

    # -------------------------------------------------------------- 章节测验

    def fetch_quiz(self, course, attachment):
        """抓取章节测验题目 [{index, type, title, options, mid}]。"""
        prop = _property(attachment)
        params = {
            "courseId": course["courseId"],
            "classId": course["clazzId"],
            "knowledgeid": prop.get("knowledgeid") or "",
            "workAnswerId": prop.get("workAnswerId") or "",
            "isOpened": "false",
            "ut": "s",
            "enc": prop.get("enc") or "",
            "jobid": prop.get("jobid") or prop.get("_jobid") or attachment.get("jobid") or "",
            "ktoken": prop.get("ktoken") or "",
            "t": prop.get("t") or "",
        }
        response = self.client.session.get(QUIZ_PAGE_URL, params=params,
                                           timeout=self.client.timeout)
        self.client._dump("quiz_%s_%s.html" % (course["courseId"], params["jobid"]),
                          response.text)
        return self._parse_quiz(response.text)

    def _parse_quiz(self, html):
        """解析测验页面：题目在 .TiMu，选项在其 ul li，题型看 input 类型。"""
        soup = BeautifulSoup(html, "html.parser")
        questions = []
        for div in soup.select(".TiMu"):
            title_el = div.select_one(".Zy_TItle") or div.select_one(".Cy_TItle")
            if title_el is None:
                continue
            title = title_el.get_text(" ", strip=True)
            options = [li.get_text(" ", strip=True) for li in div.select("ul li")]
            first_input = div.find("input")
            input_type = (first_input.get("type") or "radio") if first_input else "radio"
            questions.append({
                "index": len(questions),
                "type": _detect_type(options, input_type),
                "title": re.sub(r"^\s*\d+\s*", "", title),   # 去掉题号前缀
                "options": options,
                "mid": div.get("data-mid") or "",
            })
        return questions

    def submit_quiz(self, course, attachment, questions, answers):
        """提交测验答案。answers: {题目序号: [选项下标]}。返回 (是否成功, 消息)。"""
        prop = _property(attachment)
        job_id = prop.get("jobid") or prop.get("_jobid") or attachment.get("jobid") or ""
        items = []
        for question in questions:
            indexes = answers.get(question["index"], [])
            option = "".join(chr(65 + i) for i in indexes)   # 选项下标 → "AC" 形式
            items.append(json.dumps({"Mid": question.get("mid", ""),
                                     "option": option}, ensure_ascii=False))
        data = {
            "answer": "[" + ",".join(items) + "]",
            "enc": prop.get("enc") or "",
            "jobid": job_id,
            "knowledgeid": prop.get("knowledgeid") or "",
            "t": prop.get("t") or "",
            "clis": "1",
        }
        response = self.client.session.post(
            QUIZ_SUBMIT_URL, data=data,
            params={
                "courseId": course["courseId"],
                "classId": course["clazzId"],
                "knowledgeid": prop.get("knowledgeid") or "",
                "jobid": job_id,
                "workRelationId": prop.get("workRelationId") or "",
                "enc": prop.get("enc") or "",
                "ut": "s",
                "isOpened": "false",
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=self.client.timeout)
        self.client._dump("quiz_submit_%s.txt" % job_id, response.text)
        try:
            result = response.json()
            if result.get("status") is True or result.get("ok"):
                return True, "提交成功"
            return False, "服务端返回：%s" % json.dumps(result, ensure_ascii=False)[:200]
        except ValueError:
            # 部分版本提交成功返回精简 HTML
            if "成功" in response.text:
                return True, "提交完成"
            return False, "提交返回非 JSON（HTTP %s）" % response.status_code

    # -------------------------------------------------------------- 编排

    def run(self, course, knowledge_ids, speed=1.0, do_video=True,
            do_quiz=False, do_doc=True, review=False, ai_answerer=None,
            stop_check=None):
        """执行章节自动化学习（knowledge_ids 为选中的章节 ID 列表）。

        :param review: 复习模式——已完成的任务点也从 0 重新学习
        """
        stats = {"chaptersDone": 0, "chaptersTotal": 0, "videos": 0,
                 "videoSeconds": 0, "docs": 0, "quizzes": 0,
                 "unsupported": 0, "errors": 0}
        all_chapters = self.get_chapters(course)
        wanted = set(knowledge_ids)
        selected = [c for c in all_chapters if c["knowledgeId"] in wanted]
        stats["chaptersTotal"] = len(selected)
        self.emit("meta", stats=dict(stats))

        stopped = False
        for chapter in selected:
            if stop_check and stop_check():
                self.emit("log", message="已停止")
                stopped = True
                break
            self.emit("chapter_start", name=chapter["name"])
            try:
                attachments, userid = self.get_chapter_cards(course, chapter)
            except (StudyError, requests.RequestException) as exc:
                stats["errors"] += 1
                self.emit("error", message="「%s」任务点获取失败：%s" % (chapter["name"], exc))
                continue
            if not attachments:
                self.emit("log", message="「%s」无任务点，跳过" % chapter["name"])
            for attachment in attachments:
                if stop_check and stop_check():
                    stopped = True
                    break
                atype = attachment.get("type")
                try:
                    if atype in ("video", "video2") and do_video:
                        self._run_video(course, attachment, userid, speed, stats,
                                        stop_check, review)
                    elif atype in ("document", "ppt") and do_doc:
                        self._run_document(course, attachment, chapter, userid,
                                           stats, stop_check)
                    elif atype == "workid" and do_quiz:
                        self._run_quiz(course, attachment, ai_answerer, stats,
                                       stop_check)
                    elif atype not in ("video", "video2", "document", "ppt", "workid"):
                        stats["unsupported"] += 1
                        self.emit("unsupported", attachmentType=atype or "unknown",
                                  message="暂不支持的任务点，已转人工处理")
                except StudyStopped:
                    stopped = True
                    self.emit("log", message="已停止")
                    break
            if stopped:
                break
            stats["chaptersDone"] += 1
            self.emit("chapter_done", name=chapter["name"], stats=dict(stats))
        if stopped:
            self.emit("stopped", stats=dict(stats))
        else:
            self.emit("done", stats=dict(stats))
        result = dict(stats)
        result["stopped"] = stopped
        return result

    def _run_video(self, course, attachment, userid, speed, stats, stop_check,
                   review=False):
        """执行单个视频任务点。"""
        prop = _property(attachment)
        title = prop.get("name") or prop.get("title") or "未命名视频"
        self.emit("video_start", name=title)
        try:
            ok, duration, played = self.watch_video(
                course, attachment, userid=userid, speed=speed,
                stop_check=stop_check, review=review,
                on_progress=lambda p, d: self.emit(
                    "video_progress", name=title, played=p, duration=d))
        except StudyStopped:
            raise
        except (StudyError, requests.RequestException) as exc:
            stats["errors"] += 1
            self.emit("error", message="视频「%s」播放失败：%s" % (title, exc))
            return
        stats["videos"] += 1
        stats["videoSeconds"] += played
        if ok:
            self.emit("video_done", name=title, played=played, duration=duration)
        else:
            stats["errors"] += 1
            self.emit("error", message="视频「%s」未完成（%d/%d 秒）" % (title, played, duration))

    def _run_document(self, course, attachment, chapter, userid, stats,
                      stop_check=None):
        """执行单个文档/PPT 任务点：上报阅读。"""
        prop = _property(attachment)
        title = prop.get("name") or prop.get("title") or "未命名文档"
        self.emit("doc_start", name=title)
        try:
            ok, message = self.read_document(course, attachment, chapter, userid,
                                             stop_check=stop_check)
        except StudyStopped:
            raise
        except (StudyError, requests.RequestException) as exc:
            stats["errors"] += 1
            self.emit("error", message="文档「%s」阅读失败：%s" % (title, exc))
            return
        if ok:
            stats["docs"] += 1
            self.emit("doc_done", name=title)
        else:
            stats["errors"] += 1
            self.emit("error", message="文档「%s」阅读未成功：%s" % (title, message))

    def _run_quiz(self, course, attachment, ai_answerer, stats,
                  stop_check=None):
        """执行单个章节测验：抓题 → AI 答题 → 提交。"""
        prop = _property(attachment)
        title = prop.get("title") or "章节测验"
        if ai_answerer is None or not ai_answerer.available():
            self.emit("error", message="未配置 AI，跳过测验「%s」" % title)
            return
        if stop_check and stop_check():
            raise StudyStopped("章节测验已停止")
        self.emit("quiz_start", name=title)
        try:
            questions = self.fetch_quiz(course, attachment)
        except (StudyError, requests.RequestException) as exc:
            stats["errors"] += 1
            self.emit("error", message="测验「%s」题目获取失败：%s" % (title, exc))
            return
        if not questions:
            stats["errors"] += 1
            self.emit("error", message="测验「%s」未解析到题目" % title)
            return
        if stop_check and stop_check():
            raise StudyStopped("章节测验已停止")
        self.emit("quiz_questions", name=title, count=len(questions))
        try:
            answers = ai_answerer.answer(questions)
        except Exception as exc:  # AIError / 网络异常
            stats["errors"] += 1
            self.emit("error", message="测验「%s」AI 答题失败：%s" % (title, exc))
            return
        if stop_check and stop_check():
            raise StudyStopped("章节测验已停止")
        self.emit("quiz_answers", name=title, questions=questions, answers=answers)
        try:
            ok, message = self.submit_quiz(course, attachment, questions, answers)
        except (StudyError, requests.RequestException) as exc:
            stats["errors"] += 1
            self.emit("error", message="测验「%s」提交失败：%s" % (title, exc))
            return
        if ok:
            stats["quizzes"] += 1
            self.emit("quiz_done", name=title, ok=True, message=message)
        else:
            stats["errors"] += 1
            self.emit("error", message="测验「%s」提交未成功：%s" %
                      (title, message))
