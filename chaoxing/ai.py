# -*- coding: utf-8 -*-
"""AI 答题模块（OpenAI 兼容 Chat Completions 接口）。

支持任何 OpenAI 兼容服务，例如：
- OpenAI:    base_url = https://api.openai.com/v1
- DeepSeek:  base_url = https://api.deepseek.com/v1
- 智谱 GLM:  base_url = https://open.bigmodel.cn/api/paas/v4
- 月之暗面:   base_url = https://api.moonshot.cn/v1
"""

import json
import re

import requests

SYSTEM_PROMPT = """你是学习通章节测验的答题助手。
输入是题目 JSON 数组，每题包含：
- index: 题目序号（从 0 开始）
- type: 题型（single=单选题 / multiple=多选题 / judge=判断题）
- title: 题干
- options: 选项文本数组（判断题固定为两项，如 ["正确","错误"]）
请选出正确答案。判断题：选"正确"返回下标 0，选"错误"返回下标 1。
严格只输出一个 JSON 数组，每项形如 {"index": 0, "answers": [0]}，
多选题 answers 包含多个下标。不要输出任何解释、markdown 代码块或其他内容。"""


class AIError(Exception):
    """AI 答题异常。"""


class AINotConfigured(AIError):
    """未配置 AI API。"""


class AIParseError(AIError):
    """AI 返回内容解析失败。"""


class AIAnswerer:
    """基于 OpenAI 兼容接口的答题器：题目列表 → {题目序号: [选项下标]}。"""

    def __init__(self, base_url, api_key, model, timeout=60):
        self.url = (base_url or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
        self.api_key = api_key
        self.model = model or "gpt-4o-mini"
        self.timeout = timeout

    def available(self):
        return bool(self.api_key)

    def answer(self, questions):
        """questions: [{index, type, title, options}] → {index: [选项下标, ...]}。"""
        if not questions:
            return {}
        if not self.available():
            raise AINotConfigured("未配置 AI API Key")
        response = requests.post(
            self.url,
            json={
                "model": self.model,
                "temperature": 0,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": json.dumps(questions, ensure_ascii=False)},
                ],
            },
            headers={
                "Authorization": "Bearer %s" % self.api_key,
                "Content-Type": "application/json",
            },
            timeout=self.timeout,
        )
        if response.status_code != 200:
            raise AIError("AI 接口 HTTP %s：%s" % (response.status_code, response.text[:200]))
        try:
            content = response.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError):
            raise AIError("AI 接口响应格式异常：%s" % response.text[:200])
        return self._parse(content, questions)

    @staticmethod
    def _parse(content, questions):
        """容错解析 AI 返回：提取 JSON 数组并校验下标合法性。"""
        match = re.search(r"\[.*\]", content, re.S)
        if not match:
            raise AIParseError("AI 返回无法解析：%s" % content[:200])
        try:
            data = json.loads(match.group(0))
        except ValueError:
            raise AIParseError("AI 返回 JSON 非法：%s" % content[:200])

        type_map = {q["index"]: q["type"] for q in questions}
        option_counts = {q["index"]: len(q["options"]) for q in questions}
        result = {}
        for item in data:
            try:
                index = int(item["index"])
                answers = [int(a) for a in item["answers"]]
            except (KeyError, TypeError, ValueError):
                continue
            qtype = type_map.get(index)
            count = option_counts.get(index, 0)
            if qtype is None or count == 0:
                continue
            answers = [a for a in answers if 0 <= a < count]
            if not answers:
                continue
            if qtype in ("single", "judge"):
                answers = answers[:1]  # 单选/判断只保留第一个
            result[index] = answers
        return result
