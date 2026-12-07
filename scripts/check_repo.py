#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""仓库自检：在提交 / CI 前确认 fpk 工程结构、JSON 与换行符没有问题。

用法：
    python scripts/check_repo.py
退出码：0 全部通过，1 存在问题。
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "memclean")

REQUIRED_FILES = [
    "manifest",
    "ICON.PNG",
    "ICON_256.PNG",
    "config/privilege",
    "config/resource",
    "app/server.py",
    "app/config.default.json",
    "app/www/index.html",
    "app/www/style.css",
    "app/www/app.js",
    "cmd/main",
]

REQUIRED_DIRS = ["app", "app/ui", "app/www", "cmd", "config", "wizard"]

JSON_FILES = [
    "app/config.default.json",
    "app/ui/config",
    "config/privilege",
    "config/resource",
    "wizard/install",
]

MANIFEST_FIELDS = ["appname", "version", "display_name", "desc", "source", "platform"]

BINARY_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".ico", ".fpk")

errors = []
warnings = []


def fail(message):
    errors.append(message)


def parse_manifest():
    path = os.path.join(APP, "manifest")
    data = {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                data[key.strip()] = value.strip()
    except OSError as exc:
        fail("无法读取 manifest：%s" % exc)
    return data


def check_structure():
    for rel in REQUIRED_FILES:
        if not os.path.isfile(os.path.join(APP, rel)):
            fail("缺少文件：memclean/%s" % rel)
    for rel in REQUIRED_DIRS:
        if not os.path.isdir(os.path.join(APP, rel)):
            fail("缺少目录：memclean/%s" % rel)

    # 桌面入口声明的图标必须存在
    entry = os.path.join(APP, "app/ui/config")
    if os.path.isfile(entry):
        try:
            with open(entry, "r", encoding="utf-8") as handle:
                config = json.load(handle)
            for _, item in (config.get(".url") or {}).items():
                icon = item.get("icon") or ""
                if "{0}" in icon:
                    for size in (64, 256):
                        path = os.path.join(APP, "app/ui", icon.replace("{0}", str(size)))
                        if not os.path.isfile(path):
                            fail("入口图标缺失：%s" % os.path.relpath(path, ROOT))
                elif icon and not os.path.isfile(os.path.join(APP, "app/ui", icon)):
                    fail("入口图标缺失：%s" % icon)
        except (OSError, ValueError) as exc:
            fail("app/ui/config 无法解析：%s" % exc)


def check_json():
    for rel in JSON_FILES:
        path = os.path.join(APP, rel)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as handle:
                json.load(handle)
        except ValueError as exc:
            fail("JSON 格式错误：memclean/%s -> %s" % (rel, exc))
        except OSError as exc:
            fail("无法读取：memclean/%s -> %s" % (rel, exc))


def check_manifest():
    data = parse_manifest()
    for field in MANIFEST_FIELDS:
        if not data.get(field):
            fail("manifest 缺少字段：%s" % field)
    if data.get("appname") and not data["appname"].replace("-", "").isalnum():
        fail("manifest.appname 建议只使用小写字母、数字与连字符")
    if data.get("platform") not in ("x86", "arm", "all"):
        fail("manifest.platform 只能是 x86 / arm / all，当前为：%s" % data.get("platform"))
    if data.get("source") != "thirdparty":
        warnings.append("manifest.source 通常应为 thirdparty")
    return data


def check_line_endings():
    for dirpath, _, filenames in os.walk(APP):
        if "__pycache__" in dirpath:
            continue
        for name in filenames:
            if name.lower().endswith(BINARY_SUFFIXES):
                continue
            path = os.path.join(dirpath, name)
            try:
                with open(path, "rb") as handle:
                    data = handle.read()
            except OSError:
                continue
            if b"\r\n" in data:
                fail("检测到 CRLF 换行（设备上的 bash 会报错）：%s" % os.path.relpath(path, ROOT))
            if data.startswith(b"\xef\xbb\xbf"):
                warnings.append("文件带 UTF-8 BOM：%s" % os.path.relpath(path, ROOT))


def check_wizard():
    path = os.path.join(APP, "wizard/install")
    if not os.path.isfile(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as handle:
            steps = json.load(handle)
    except (OSError, ValueError):
        return  # 已由 check_json 报告
    if not isinstance(steps, list) or not steps:
        fail("wizard/install 应该是非空数组")
        return
    for index, step in enumerate(steps):
        if not isinstance(step, dict) or not isinstance(step.get("items"), list):
            fail("wizard/install 第 %d 步缺少 items 数组" % (index + 1))
            continue
        for item in step["items"]:
            field = item.get("field")
            if field and field.startswith("TRIM_"):
                fail("向导字段不能使用 TRIM_ 前缀：%s" % field)


def main():
    if not os.path.isdir(APP):
        print("找不到 memclean/ 目录")
        return 1

    check_structure()
    check_json()
    manifest = check_manifest()
    check_line_endings()
    check_wizard()

    for message in warnings:
        print("WARN  %s" % message)
    for message in errors:
        print("ERROR %s" % message)

    print("")
    print("appname = %s，version = %s" % (manifest.get("appname", "?"), manifest.get("version", "?")))
    if errors:
        print("检查失败：%d 个问题" % len(errors))
        return 1
    print("检查通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
