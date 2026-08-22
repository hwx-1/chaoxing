#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""学习通(超星)课程信息抓取工具。

登录学习通学生账号，抓取：
  1. 学生信息（姓名 / UID / 学校等）
  2. 全部课程及课程详情（教师 / 学校 / 封面 / 课程入口）
  3. 每门课程下的考试、作业（含完成状态与截止时间）
  4. 每门课程下的签到活动及签到类型（普通/拍照/手势/位置/签到码/二维码）

用法示例：
  python main.py -u 手机号 -p 密码
  python main.py -u 手机号 -p 密码 --courses 高等数学,英语 --json result.json
  python main.py                      # 交互式输入账号密码
  CHAOXING_PHONE=... CHAOXING_PASSWORD=... python main.py

凭证获取优先级：命令行参数 > 环境变量 > 交互式输入。
仅用于个人账号的信息查询，请勿用于代签等违规用途。
"""

import argparse
import getpass
import json
import os
import sys
import unicodedata

from chaoxing.client import ChaoxingClient, ChaoxingError, LoginError


# ------------------------------------------------------------------ 表格渲染（中英文宽度对齐）

def _display_width(text):
    return sum(2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
               for char in text)


def _pad(text, width):
    return text + " " * max(0, width - _display_width(text))


def render_table(headers, rows):
    widths = [_display_width(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], _display_width(str(cell)))
    lines = [" | ".join(_pad(header, width)
                        for header, width in zip(headers, widths))]
    lines.append("-+-".join("-" * width for width in widths))
    for row in rows:
        lines.append(" | ".join(_pad(str(cell), width)
                                for cell, width in zip(row, widths)))
    return "\n".join(lines)


# ------------------------------------------------------------------ 报告输出

def print_report(report):
    student = report.get("student", {})
    print("\n========== 学生信息 ==========")
    fields = [("姓名", "name"), ("UID", "uid"), ("学校fid", "fid"), ("手机号", "phone")]
    for label, key in fields:
        if student.get(key):
            print("  %s: %s" % (label, student[key]))

    courses = report.get("courses", [])
    print("\n========== 课程总览（共 %d 门）==========" % len(courses))
    if courses:
        rows = []
        for index, course in enumerate(courses, 1):
            rows.append([
                index,
                course.get("name") or "(未命名)",
                course.get("teacher") or "-",
                course.get("courseId", ""),
                course.get("clazzId", ""),
                len(course.get("signs", [])),
                len(course.get("homeworks", [])),
                len(course.get("exams", [])),
            ])
        print(render_table(
            ["#", "课程", "教师", "课程ID", "班级ID", "签到", "作业", "考试"], rows))

    total_sign = total_homework = total_exam = 0
    pending_sign = pending_homework = pending_exam = 0

    for index, course in enumerate(courses, 1):
        name = course.get("name") or "(未命名)"
        print("\n──── [%d/%d] %s ────" % (index, len(courses), name))
        details = []
        if course.get("teacher"):
            details.append("教师: %s" % course["teacher"])
        if course.get("school"):
            details.append("学校ID: %s" % course["school"])
        if details:
            print("  " + "  |  ".join(details))

        if "signs" in course:
            signs = course["signs"]
            total_sign += len(signs)
            pending_sign += sum(1 for s in signs if s.get("signStatus") == "未签到")
            print("  [签到] 共 %d 条" % len(signs))
            if signs:
                rows = [[s.get("startTime", ""), s.get("name", ""),
                         s.get("signType", ""), s.get("signStatus", "")]
                        for s in signs]
                print(render_table(["开始时间", "名称", "签到类型", "状态"], rows))

        if "homeworks" in course:
            homeworks = course["homeworks"]
            total_homework += len(homeworks)
            pending_homework += sum(1 for h in homeworks if "未" in h.get("status", ""))
            print("  [作业] 共 %d 条" % len(homeworks))
            if homeworks:
                rows = [[h.get("title", ""), h.get("status", ""), h.get("deadline", "")]
                        for h in homeworks]
                print(render_table(["名称", "状态", "截止时间"], rows))

        if "exams" in course:
            exams = course["exams"]
            total_exam += len(exams)
            pending_exam += sum(1 for e in exams if "未" in e.get("status", ""))
            print("  [考试] 共 %d 条" % len(exams))
            if exams:
                rows = [[e.get("title", ""), e.get("status", ""), e.get("deadline", "")]
                        for e in exams]
                print(render_table(["名称", "状态", "截止时间"], rows))

        for error in course.get("errors", []):
            print("  ! %s" % error)

    print("\n========== 汇总 ==========")
    print("  签到: %d 条（未签到 %d）" % (total_sign, pending_sign))
    print("  作业: %d 条（未完成 %d）" % (total_homework, pending_homework))
    print("  考试: %d 条（未完成 %d）" % (total_exam, pending_exam))


# ------------------------------------------------------------------ 入口

def parse_args():
    parser = argparse.ArgumentParser(
        prog="main.py",
        description="学习通(超星)课程信息抓取工具：课程 / 详情 / 作业 / 考试 / 签到类型",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("用法示例：")[-1].split("凭证获取优先级")[0],
    )
    parser.add_argument("-u", "--phone", help="学习通账号（手机号），缺省读取环境变量 CHAOXING_PHONE 或交互输入")
    parser.add_argument("-p", "--password", help="学习通密码，缺省读取环境变量 CHAOXING_PASSWORD 或交互输入")
    parser.add_argument("--courses", help="仅抓取课程名包含指定关键词的课程，多个用英文逗号分隔")
    parser.add_argument("--json", nargs="?", const="chaoxing_export.json", metavar="PATH",
                        help="将完整结果导出为 JSON（缺省文件名 chaoxing_export.json）")
    parser.add_argument("--skip-sign", action="store_true", help="跳过签到抓取")
    parser.add_argument("--skip-homework", action="store_true", help="跳过作业抓取")
    parser.add_argument("--skip-exam", action="store_true", help="跳过考试抓取")
    parser.add_argument("--sleep", type=float, default=0.4, metavar="SECONDS",
                        help="相邻请求间隔秒数，防限频（默认 0.4）")
    parser.add_argument("--max-sign-detail", type=int, default=20, metavar="N",
                        help="每门课程最多获取详情的签到条数（默认 20）")
    parser.add_argument("--debug", action="store_true",
                        help="调试模式：原始响应转储到 .debug/ 目录")
    return parser.parse_args()


def resolve_credentials(args):
    phone = args.phone or os.environ.get("CHAOXING_PHONE") or ""
    password = args.password or os.environ.get("CHAOXING_PASSWORD") or ""
    if not phone:
        phone = input("学习通账号（手机号）: ").strip()
    if not password:
        password = getpass.getpass("学习通密码: ")
    if not phone or not password:
        raise SystemExit("× 账号或密码为空，退出。")
    return phone, password


def main():
    args = parse_args()
    phone, password = resolve_credentials(args)

    client = ChaoxingClient(sleep=args.sleep, debug=args.debug)
    try:
        scheme = client.login(phone, password)
    except LoginError as exc:
        print("× %s" % exc)
        sys.exit(1)
    print("√ 登录成功（%s 加密方案）" % ("AES" if scheme == "aes" else "DES"))

    def progress(done, total, course):
        print("→ 抓取课程 [%d/%d]: %s" % (done, total, course.get("name") or course["courseId"]))

    try:
        report = client.fetch_all(
            fetch_sign=not args.skip_sign,
            fetch_homework=not args.skip_homework,
            fetch_exam=not args.skip_exam,
            course_filter=args.courses,
            max_sign_detail=args.max_sign_detail,
            progress=progress,
        )
    except (ChaoxingError, Exception) as exc:  # 网络异常等
        print("× 抓取失败：%s" % exc)
        sys.exit(1)

    print_report(report)

    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2)
        print("\n√ 完整结果已导出：%s" % os.path.abspath(args.json))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n已取消。")
        sys.exit(130)
