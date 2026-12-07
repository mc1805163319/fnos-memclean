#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""内存定时清理 (memclean) —— 飞牛 fnOS 应用后台服务

职责：
  1. 按配置的间隔 / 阈值，释放 Linux 页缓存与目录缓存；
  2. 通过 Unix Socket 提供本地 HTTP 面板与 JSON API，
     由飞牛统一网关 (gatewayPrefix=/app/memclean) 转发。

只使用 Python3 标准库，不依赖任何第三方包。
环境变量（由 cmd/main 注入）：
  MC_CONF    配置文件路径        MC_VAR    数据目录
  MC_SOCKET  Unix Socket 路径    MC_PREFIX 网关前缀
  MC_VERSION 版本号              MC_WWW    静态页面目录
调试用可选变量：
  MC_MEMINFO / MC_DROP_CACHES / MC_COMPACT / MC_DRY_RUN / MC_PORT
"""

import json
import os
import random
import re
import signal
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import ThreadingMixIn
from urllib.parse import urlparse, parse_qs

try:  # POSIX 下的 Unix Socket 服务器；非 POSIX 平台仅用于本地调试页面
    from socketserver import UnixStreamServer
except ImportError:  # pragma: no cover
    UnixStreamServer = None

APP_NAME = "memclean"

CONF_PATH = os.environ.get("MC_CONF", "")
VAR_DIR = os.environ.get("MC_VAR", "")
SOCKET_PATH = os.environ.get("MC_SOCKET", "")
PREFIX = (os.environ.get("MC_PREFIX") or "/app/" + APP_NAME).rstrip("/")
VERSION = os.environ.get("MC_VERSION") or "1.0.0"
WWW_DIR = os.environ.get("MC_WWW", os.path.join(os.path.dirname(os.path.abspath(__file__)), "www"))
LISTEN_PORT = os.environ.get("MC_PORT", "")

MEMINFO_PATH = os.environ.get("MC_MEMINFO", "/proc/meminfo")
DROP_CACHES_PATH = os.environ.get("MC_DROP_CACHES", "/proc/sys/vm/drop_caches")
COMPACT_PATH = os.environ.get("MC_COMPACT", "/proc/sys/vm/compact_memory")
DRY_RUN = os.environ.get("MC_DRY_RUN", "0") in ("1", "true", "yes")

CONF_FILE = CONF_PATH or os.path.join(VAR_DIR or ".", "config.json")
LOG_FILE = os.path.join(VAR_DIR or ".", "memclean.log")
HISTORY_FILE = os.path.join(VAR_DIR or ".", "history.json")
REBOOT_STATE_FILE = os.path.join(VAR_DIR or ".", "reboot-state.json")
REBOOT_HISTORY_FILE = os.path.join(VAR_DIR or ".", "reboot-history.json")

MAX_HISTORY = 200
MAX_REBOOT_HISTORY = 30
REBOOT_MIN_UPTIME = 600  # 系统启动不足 10 分钟时跳过定时重启，避免重启风暴
MAX_BODY = 32 * 1024
LOG_ROTATE_BYTES = 1024 * 1024
LOG_KEEP_LINES = 400

DEFAULT_CONFIG = {
    "enabled": True,
    "intervalMinutes": 60,
    "mode": "auto",
    "threshold": 80,
    "level": 3,
    "compact": False,
    "cleanSwap": False,
    "runOnStart": False,
    "rebootEnabled": False,
    "rebootStart": "03:00",
    "rebootEnd": "05:00",
}

TRIGGER_LABEL = {"schedule": "定时", "manual": "手动", "startup": "启动"}

TIME_PATTERN = re.compile(r"^(\d{1,2}):(\d{2})$")


# --------------------------------------------------------------------------- #
# 工具函数
# --------------------------------------------------------------------------- #
def now_ts():
    return int(time.time())


def fmt_kb(kb):
    """把 KB 数值格式化成便于阅读的字符串（用于日志）。"""
    try:
        kb = float(kb)
    except (TypeError, ValueError):
        return "0"
    for unit, size in (("GB", 1024 * 1024), ("MB", 1024)):
        if kb >= size:
            return "%.1f %s" % (kb / size, unit)
    return "%d KB" % int(kb)


def clamp_int(value, low, high, default):
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def as_bool(value, default=False):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return default


def parse_hhmm(value, default):
    """把 HH:MM 字符串收敛成合法取值。"""
    matched = TIME_PATTERN.match(str(value or "").strip())
    if not matched:
        return default
    hour, minute = int(matched.group(1)), int(matched.group(2))
    if hour > 23 or minute > 59:
        return default
    return "%02d:%02d" % (hour, minute)


def hhmm_to_minutes(value, default_minutes=180):
    matched = TIME_PATTERN.match(str(value or "").strip())
    if not matched:
        return default_minutes
    hour, minute = int(matched.group(1)), int(matched.group(2))
    if hour > 23 or minute > 59:
        return default_minutes
    return hour * 60 + minute


def local_midnight(ts):
    """返回 ts 所在本地日期的 00:00 时间戳。"""
    local = time.localtime(ts)
    return time.mktime((local.tm_year, local.tm_mon, local.tm_mday, 0, 0, 0, 0, 0, -1))


def read_uptime():
    try:
        with open("/proc/uptime", "r", encoding="ascii", errors="replace") as handle:
            return float(handle.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def plan_reboot(cfg, marker_ts, now):
    """在“重启时间段”里为今天 / 明天挑一个随机时刻。

    marker_ts 用于标记已经处理过的窗口（重启过或主动跳过），避免同一窗口内重复重启。
    返回 {"ts": 计划时刻, "windowStart": 窗口开始, "windowEnd": 窗口结束} 或 None。
    """
    start_min = hhmm_to_minutes(cfg.get("rebootStart"), 180)
    end_min = hhmm_to_minutes(cfg.get("rebootEnd"), 300)
    if end_min == start_min:
        end_min = (start_min + 60) % 1440
    length = (end_min - start_min) % 1440 or 1440

    base = local_midnight(now)
    for day in range(0, 3):
        window_start = base + day * 86400 + start_min * 60
        window_end = window_start + length * 60
        if window_end <= now + 60:
            continue
        if marker_ts and window_start <= marker_ts <= window_end:
            continue
        earliest = max(now + 180, window_start)
        if earliest >= window_end - 30:
            continue
        latest = max(earliest, window_end - 30)
        planned = random.uniform(earliest, latest) if latest > earliest else earliest
        planned = int(planned) - int(planned) % 60  # 取整到分钟，便于阅读
        return {
            "ts": int(planned),
            "windowStart": int(window_start),
            "windowEnd": int(window_end),
        }
    return None


def sanitize_config(raw):
    """把任意输入收敛成合法配置，附带提示信息。"""
    cfg = dict(DEFAULT_CONFIG)
    warnings = []
    if not isinstance(raw, dict):
        return cfg, ["配置格式不正确，已恢复默认值"]

    cfg["enabled"] = as_bool(raw.get("enabled", True), True)

    raw_interval = raw.get("intervalMinutes")
    interval = clamp_int(raw_interval, 5, 10080, 60)
    if raw_interval is not None and str(raw_interval).strip() != str(interval):
        warnings.append("清理间隔需在 5 ~ 10080 分钟之间，已自动调整为 %d 分钟" % interval)
    cfg["intervalMinutes"] = interval

    mode = str(raw.get("mode", "auto")).strip().lower()
    cfg["mode"] = "always" if mode == "always" else "auto"

    raw_threshold = raw.get("threshold")
    threshold = clamp_int(raw_threshold, 30, 99, 80)
    if raw_threshold is not None and str(raw_threshold).strip() != str(threshold):
        warnings.append("阈值需在 30 ~ 99 之间，已自动调整为 %d%%" % threshold)
    cfg["threshold"] = threshold

    cfg["level"] = clamp_int(raw.get("level"), 1, 3, 3)
    cfg["compact"] = as_bool(raw.get("compact", False), False)
    cfg["cleanSwap"] = as_bool(raw.get("cleanSwap", False), False)
    cfg["runOnStart"] = as_bool(raw.get("runOnStart", False), False)

    cfg["rebootEnabled"] = as_bool(raw.get("rebootEnabled", False), False)
    cfg["rebootStart"] = parse_hhmm(raw.get("rebootStart"), "03:00")
    cfg["rebootEnd"] = parse_hhmm(raw.get("rebootEnd"), "05:00")
    if raw.get("rebootStart") is not None and str(raw.get("rebootStart")).strip() != cfg["rebootStart"]:
        warnings.append("重启时间段开始时间格式不正确，已改用 %s" % cfg["rebootStart"])
    if raw.get("rebootEnd") is not None and str(raw.get("rebootEnd")).strip() != cfg["rebootEnd"]:
        warnings.append("重启时间段结束时间格式不正确，已改用 %s" % cfg["rebootEnd"])
    return cfg, warnings


def read_mem():
    """读取 /proc/meminfo，返回以 KB 为单位的统计数据。"""
    info = {}
    try:
        with open(MEMINFO_PATH, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                key, _, rest = line.partition(":")
                matched = re.match(r"\s*(\d+)", rest)
                if matched:
                    info[key.strip()] = int(matched.group(1))
    except OSError as exc:
        raise RuntimeError("无法读取 %s：%s" % (MEMINFO_PATH, exc))

    total = info.get("MemTotal", 0)
    free = info.get("MemFree", 0)
    buffers = info.get("Buffers", 0)
    cached = info.get("Cached", 0)
    sreclaimable = info.get("SReclaimable", 0)
    shmem = info.get("Shmem", 0)
    cache = max(0, buffers + cached + sreclaimable - shmem)
    available = info.get("MemAvailable")
    if available is None:
        available = free + cache
    used = max(0, total - free)
    real_used = max(0, total - available)
    swap_total = info.get("SwapTotal", 0)
    swap_free = info.get("SwapFree", 0)

    def pct(part, whole):
        return round(part * 100.0 / whole, 1) if whole else 0.0

    return {
        "totalKB": total,
        "freeKB": free,
        "availableKB": available,
        "cacheKB": cache,
        "buffersKB": buffers,
        "cachedKB": cached,
        "usedKB": used,
        "usedPct": pct(used, total),
        "realUsedKB": real_used,
        "realUsedPct": pct(real_used, total),
        "swapTotalKB": swap_total,
        "swapFreeKB": swap_free,
        "swapUsedKB": max(0, swap_total - swap_free),
        "swapUsedPct": pct(max(0, swap_total - swap_free), swap_total),
    }


def mem_brief(mem):
    if not mem:
        return None
    return {
        "totalKB": mem["totalKB"],
        "freeKB": mem["freeKB"],
        "availableKB": mem["availableKB"],
        "cacheKB": mem["cacheKB"],
        "usedKB": mem["usedKB"],
        "usedPct": mem["usedPct"],
        "realUsedKB": mem["realUsedKB"],
        "realUsedPct": mem["realUsedPct"],
        "swapUsedKB": mem["swapUsedKB"],
    }


# --------------------------------------------------------------------------- #
# 应用状态
# --------------------------------------------------------------------------- #
class App(object):
    def __init__(self):
        self.started_at = now_ts()
        self.config = dict(DEFAULT_CONFIG)
        self.config_mtime = 0.0
        self.clean_lock = threading.Lock()
        self.state_lock = threading.RLock()
        self.log_lock = threading.Lock()
        self.history = []
        self.next_run = None
        self._sched_signature = None
        self._stop = False
        self.reboot_history = []
        self.reboot_marker = 0
        self.next_reboot = None
        self._reboot_signature = None

        self._ensure_dirs()
        self._load_history()
        self._load_reboot_state()
        self.reload_config(force=True)   # 首次加载时会一并安排定时重启
        self._init_schedule()

    # ---------------- 基础设施 ----------------
    def _ensure_dirs(self):
        for path in (os.path.dirname(CONF_FILE), VAR_DIR):
            if path and not os.path.isdir(path):
                try:
                    os.makedirs(path, exist_ok=True)
                except OSError:
                    pass

    def log(self, message):
        line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), message)
        with self.log_lock:
            try:
                self._rotate_log_if_needed()
                with open(LOG_FILE, "a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
            except OSError:
                pass
        try:
            print(line, flush=True)
        except Exception:
            pass

    def _rotate_log_if_needed(self):
        try:
            if os.path.getsize(LOG_FILE) <= LOG_ROTATE_BYTES:
                return
            with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as handle:
                lines = handle.readlines()
            with open(LOG_FILE, "w", encoding="utf-8") as handle:
                handle.writelines(lines[-LOG_KEEP_LINES:])
        except OSError:
            pass

    def read_log(self, lines=200):
        lines = clamp_int(lines, 1, 2000, 200)
        try:
            with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as handle:
                data = handle.readlines()
            return "".join(data[-lines:])
        except OSError:
            return ""

    # ---------------- 配置 ----------------
    def reload_config(self, force=False):
        try:
            mtime = os.path.getmtime(CONF_FILE)
        except OSError:
            mtime = 0.0
        if not os.path.exists(CONF_FILE):
            self._write_config(DEFAULT_CONFIG)
            try:
                mtime = os.path.getmtime(CONF_FILE)
            except OSError:
                pass
        if not force and mtime == self.config_mtime:
            return self.config

        raw = None
        if mtime:
            try:
                with open(CONF_FILE, "r", encoding="utf-8") as handle:
                    raw = json.load(handle)
            except (OSError, ValueError):
                raw = None
                self.log("配置文件读取失败，使用默认配置")
        cfg, _warnings = sanitize_config(raw if raw is not None else DEFAULT_CONFIG)
        changed = changed_keys(self.config, cfg)
        self.config = cfg
        self.config_mtime = mtime
        if changed:
            self.log("配置已更新：%s" % json.dumps(cfg, ensure_ascii=False))
        if self._sched_signature != self._signature(cfg):
            self._reschedule_for_config(cfg)
        if self._reboot_signature != self._reboot_key(cfg):
            self._plan_next_reboot()
        return cfg

    @staticmethod
    def _reboot_key(cfg):
        return (cfg["rebootEnabled"], cfg["rebootStart"], cfg["rebootEnd"])

    @staticmethod
    def _signature(cfg):
        return (cfg["enabled"], cfg["intervalMinutes"], cfg["runOnStart"])

    def _write_config(self, cfg):
        tmp = CONF_FILE + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(cfg, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.replace(tmp, CONF_FILE)
            return True
        except OSError as exc:
            self.log("写入配置失败：%s" % exc)
            return False

    def save_config(self, raw):
        cfg, warnings = sanitize_config(raw)
        if not self._write_config(cfg):
            return False, warnings, "配置文件写入失败"
        self.reload_config(force=True)
        return True, warnings, ""

    # ---------------- 调度 ----------------
    def _init_schedule(self):
        now = time.time()
        cfg = self.config
        if cfg["runOnStart"]:
            self.next_run = now + 20
        else:
            self.next_run = now + cfg["intervalMinutes"] * 60
        self._sched_signature = self._signature(cfg)

    def _reschedule_for_config(self, cfg):
        now = time.time()
        last_ts = self.last_entry()["ts"] if self.last_entry() else None
        self._sched_signature = self._signature(cfg)
        if not cfg["enabled"]:
            self.next_run = None
            return
        interval = cfg["intervalMinutes"] * 60
        target = (last_ts or now) + interval
        if target <= now + 5:
            target = now + interval
        self.next_run = target

    def last_entry(self):
        with self.state_lock:
            return self.history[0] if self.history else None

    def scheduler_loop(self):
        while not self._stop:
            try:
                self.reload_config()
                cfg = self.config
                if not cfg["enabled"]:
                    self.next_run = None
                else:
                    current = time.time()
                    if self.next_run is None:
                        self.next_run = current + cfg["intervalMinutes"] * 60
                    if current >= self.next_run:
                        entry = self.clean("schedule")
                        interval = self.config["intervalMinutes"] * 60
                        self.next_run = time.time() + interval
                        if entry:
                            self.log("下次计划清理：%s" % time.strftime(
                                "%Y-%m-%d %H:%M:%S", time.localtime(self.next_run)))
                self._check_reboot(time.time())
            except Exception:
                self.log("调度线程异常：%s" % traceback.format_exc().strip().replace("\n", " | "))
            time.sleep(1)

    def stop(self):
        self._stop = True

    # ---------------- 定时重启 ----------------
    def _load_reboot_state(self):
        try:
            with open(REBOOT_STATE_FILE, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict):
                self.reboot_marker = int(data.get("markerTs") or 0)
        except (OSError, ValueError, TypeError):
            self.reboot_marker = 0
        try:
            with open(REBOOT_HISTORY_FILE, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, list):
                self.reboot_history = [item for item in data if isinstance(item, dict)][:MAX_REBOOT_HISTORY]
        except (OSError, ValueError):
            self.reboot_history = []

    def _save_reboot_state(self):
        tmp = REBOOT_STATE_FILE + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump({"markerTs": self.reboot_marker}, handle)
            os.replace(tmp, REBOOT_STATE_FILE)
        except OSError:
            pass

    def _save_reboot_history(self):
        tmp = REBOOT_HISTORY_FILE + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(self.reboot_history, handle, ensure_ascii=False)
            os.replace(tmp, REBOOT_HISTORY_FILE)
        except OSError:
            pass

    def _plan_next_reboot(self):
        cfg = self.config
        self._reboot_signature = self._reboot_key(cfg)
        if not cfg["rebootEnabled"]:
            self.next_reboot = None
            return
        self.next_reboot = plan_reboot(cfg, self.reboot_marker, time.time())
        if self.next_reboot:
            self.log("下次定时重启：%s（时间段 %s ~ %s）" % (
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.next_reboot["ts"])),
                cfg["rebootStart"], cfg["rebootEnd"]))
        else:
            self.log("没有可用的重启时间段，定时重启本次未安排")

    def _check_reboot(self, now):
        cfg = self.config
        if not cfg["rebootEnabled"]:
            self.next_reboot = None
            return
        if self._reboot_signature != self._reboot_key(cfg):
            self._plan_next_reboot()
            return
        if not self.next_reboot:
            self.next_reboot = plan_reboot(cfg, self.reboot_marker, now)
            return
        if now >= self.next_reboot["ts"]:
            self.do_reboot()

    def _record_reboot(self, entry):
        with self.state_lock:
            self.reboot_history.insert(0, entry)
            del self.reboot_history[MAX_REBOOT_HISTORY:]
            self._save_reboot_history()

    def _run_reboot(self):
        for command in (["systemctl", "reboot"], ["reboot"], ["/sbin/reboot"]):
            try:
                result = subprocess.run(command, timeout=30, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, check=False)
            except OSError as exc:
                detail = "%s：%s" % (command[0], exc)
                continue
            except subprocess.TimeoutExpired:
                return True, ""
            if result.returncode == 0:
                return True, ""
            detail = "%s：退出码 %s" % (" ".join(command), result.returncode)
        return False, detail

    def do_reboot(self):
        plan = self.next_reboot or {}
        now = now_ts()
        entry = {
            "ts": now,
            "status": "ok",
            "message": "",
            "windowStart": plan.get("windowStart"),
            "windowEnd": plan.get("windowEnd"),
        }

        uptime = read_uptime()
        if uptime is not None and uptime < REBOOT_MIN_UPTIME:
            entry["status"] = "skipped"
            entry["message"] = "系统启动不足 %d 分钟，跳过本次重启" % (REBOOT_MIN_UPTIME // 60)
            self._record_reboot(entry)
            self.reboot_marker = plan.get("windowStart") or now
            self._save_reboot_state()
            self.log("定时重启已跳过：%s" % entry["message"])
            self._plan_next_reboot()
            return

        entry["message"] = "已触发系统重启"
        self.reboot_marker = now
        self._save_reboot_state()
        self._record_reboot(entry)
        self.log("定时重启：3 秒后重启系统")

        time.sleep(3)
        ok, detail = self._run_reboot()
        if ok:
            self.log("重启命令已下发，等待系统重启")
            self._plan_next_reboot()
            return

        entry["status"] = "error"
        entry["message"] = "重启命令执行失败：%s" % detail
        with self.state_lock:
            if self.reboot_history and self.reboot_history[0].get("ts") == entry["ts"]:
                self.reboot_history[0] = entry
            self._save_reboot_history()
        self.log("定时重启失败：%s" % detail)
        self.reboot_marker = 0
        self._save_reboot_state()
        self._plan_next_reboot()

    # ---------------- 清理 ----------------
    def _drop_caches(self, level):
        if DRY_RUN:
            self.log("[模拟] echo %s > %s" % (level, DROP_CACHES_PATH))
            return
        with open(DROP_CACHES_PATH, "w", encoding="ascii") as handle:
            handle.write(str(level))

    def _compact_memory(self):
        if DRY_RUN:
            self.log("[模拟] echo 1 > %s" % COMPACT_PATH)
            return
        with open(COMPACT_PATH, "w", encoding="ascii") as handle:
            handle.write("1")

    def _reclaim_swap(self, before):
        used = before.get("swapUsedKB", 0)
        if used <= 0:
            return "交换分区未使用，跳过"
        need = used + 256 * 1024
        if before.get("availableKB", 0) < need:
            return "可用内存不足以容纳已用交换区，跳过 swap 回收"
        if DRY_RUN:
            self.log("[模拟] swapoff -a && swapon -a")
            return "交换分区已回收（模拟）"
        subprocess.run(["swapoff", "-a"], timeout=180, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, check=False)
        try:
            subprocess.run(["swapon", "-a"], timeout=60, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, check=False)
        except Exception as exc:  # pragma: no cover - 极端情况
            self.log("重新启用交换分区失败：%s" % exc)
            raise
        return "交换分区已回收"

    def clean(self, trigger="manual"):
        if not self.clean_lock.acquire(False):
            return {"status": "error", "message": "已有清理任务正在执行，请稍后再试", "ts": now_ts(),
                    "trigger": trigger}

        started = time.time()
        entry = {
            "ts": now_ts(),
            "trigger": trigger,
            "status": "error",
            "message": "",
            "level": self.config["level"],
            "before": None,
            "after": None,
            "freedKB": 0,
            "durationMs": 0,
        }
        try:
            cfg = self.config
            before = read_mem()
            entry["before"] = mem_brief(before)

            if cfg["mode"] == "auto" and before["usedPct"] < cfg["threshold"]:
                entry["status"] = "skipped"
                entry["message"] = "内存占用 %.1f%% 低于阈值 %d%%，本次跳过" % (
                    before["usedPct"], cfg["threshold"])
                self.log("[%s] 跳过清理：%s" % (TRIGGER_LABEL.get(trigger, trigger), entry["message"]))
                return self._finish(entry, started)

            notes = []
            try:
                if not DRY_RUN:
                    try:
                        subprocess.run(["sync"], timeout=60, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, check=False)
                    except OSError:
                        pass  # 个别环境没有 sync 命令，不影响后续释放
                if cfg["cleanSwap"]:
                    notes.append(self._reclaim_swap(before))
                self._drop_caches(cfg["level"])
                if cfg["compact"]:
                    self._compact_memory()
            except PermissionError:
                entry["status"] = "error"
                entry["message"] = "没有写入 %s 的权限，请确认应用以 root 运行" % DROP_CACHES_PATH
                self.log("[%s] 清理失败：%s" % (TRIGGER_LABEL.get(trigger, trigger), entry["message"]))
                return self._finish(entry, started)
            except OSError as exc:
                entry["status"] = "error"
                entry["message"] = "释放缓存失败：%s" % exc
                self.log("[%s] 清理失败：%s" % (TRIGGER_LABEL.get(trigger, trigger), entry["message"]))
                return self._finish(entry, started)

            time.sleep(1.0)
            after = read_mem()
            entry["after"] = mem_brief(after)
            entry["status"] = "ok"
            freed = max(0, before["cacheKB"] - after["cacheKB"])
            entry["freedKB"] = freed
            if freed > 0:
                message = "释放缓存 %s（占用 %.1f%% → %.1f%%）" % (
                    fmt_kb(freed), before["usedPct"], after["usedPct"])
            elif before["usedPct"] - after["usedPct"] >= 0.1:
                message = "已执行清理（占用 %.1f%% → %.1f%%）" % (
                    before["usedPct"], after["usedPct"])
            else:
                message = "已执行清理，当前可释放的缓存很少（占用 %.1f%%）" % after["usedPct"]
            if notes:
                message += "；" + "；".join(notes)
            entry["message"] = message
            self.log("[%s] %s" % (TRIGGER_LABEL.get(trigger, trigger), message))
            return self._finish(entry, started)
        except Exception as exc:
            entry["status"] = "error"
            entry["message"] = "清理过程异常：%s" % exc
            self.log("清理异常：%s" % traceback.format_exc().strip().replace("\n", " | "))
            return self._finish(entry, started)
        finally:
            self.clean_lock.release()

    def _finish(self, entry, started):
        entry["durationMs"] = int((time.time() - started) * 1000)
        with self.state_lock:
            self.history.insert(0, entry)
            del self.history[MAX_HISTORY:]
            self._save_history()
        return entry

    # ---------------- 历史 ----------------
    def _load_history(self):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, list):
                self.history = [item for item in data if isinstance(item, dict)][:MAX_HISTORY]
        except (OSError, ValueError):
            self.history = []

    def _save_history(self):
        tmp = HISTORY_FILE + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(self.history, handle, ensure_ascii=False)
            os.replace(tmp, HISTORY_FILE)
        except OSError:
            pass

    # ---------------- 对外快照 ----------------
    def snapshot(self, user="", is_admin=True):
        mem = None
        mem_error = ""
        try:
            mem = read_mem()
        except Exception as exc:
            mem_error = str(exc)

        cfg = self.config
        next_run = self.next_run if cfg["enabled"] else None
        with self.state_lock:
            last = self.history[0] if self.history else None
            recent = self.history[:20]
            reboot_last = self.reboot_history[0] if self.reboot_history else None
            reboot_recent = self.reboot_history[:10]

        plan = self.next_reboot if cfg["rebootEnabled"] else None

        return {
            "app": {
                "name": APP_NAME,
                "version": VERSION,
                "pid": os.getpid(),
                "startedAt": self.started_at,
                "uptimeSec": now_ts() - self.started_at,
                "dryRun": DRY_RUN,
                "python": platform_python(),
                "prefix": PREFIX,
            },
            "mem": mem,
            "memError": mem_error,
            "config": cfg,
            "schedule": {
                "enabled": cfg["enabled"],
                "intervalMinutes": cfg["intervalMinutes"],
                "nextRunTs": int(next_run * 1000) if next_run else None,
                "lastEntry": last,
            },
            "history": recent,
            "reboot": {
                "enabled": cfg["rebootEnabled"],
                "start": cfg["rebootStart"],
                "end": cfg["rebootEnd"],
                "nextTs": int(plan["ts"] * 1000) if plan else None,
                "windowStartTs": int(plan["windowStart"] * 1000) if plan else None,
                "windowEndTs": int(plan["windowEnd"] * 1000) if plan else None,
                "last": reboot_last,
                "history": reboot_recent,
            },
            "user": {"name": user or "", "isAdmin": bool(is_admin)},
            "serverTime": now_ts() * 1000,
        }


def platform_python():
    return "%d.%d.%d" % sys.version_info[:3]


def changed_keys(old, new):
    return [key for key in new if old.get(key) != new.get(key)]


# --------------------------------------------------------------------------- #
# HTTP 服务
# --------------------------------------------------------------------------- #
STATIC_FILES = {
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/icon.png": ("icon.png", "image/png"),
}

# 页面里的静态资源用绝对路径，避免入口地址没有结尾斜杠时相对路径解析错误
INDEX_CACHE = {"mtime": 0.0, "html": b""}


def render_index():
    """读取 index.html，把 {{PREFIX}} 替换成真实网关前缀（带 mtime 缓存）。"""
    path = os.path.join(WWW_DIR, "index.html")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    if INDEX_CACHE["mtime"] != mtime or not INDEX_CACHE["html"]:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                html = handle.read().replace("{{PREFIX}}", PREFIX)
        except OSError:
            return None
        INDEX_CACHE["mtime"] = mtime
        INDEX_CACHE["html"] = html.encode("utf-8")
    return INDEX_CACHE["html"]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "memclean/" + VERSION
    sys_version = ""

    # ---- 基础输出 ----
    def log_message(self, fmt, *args):
        return

    def _send(self, code, body, content_type, extra_headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("Connection", "close")
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        self.close_connection = True

    def _json(self, payload, code=200):
        self._send(code, json.dumps(payload, ensure_ascii=False),
                   "application/json; charset=utf-8")

    def _error(self, code, message):
        self._json({"ok": False, "message": message}, code)

    # ---- 请求上下文 ----
    def _path(self):
        path = urlparse(self.path).path or "/"
        if PREFIX and (path == PREFIX or path.startswith(PREFIX + "/")):
            path = path[len(PREFIX):] or "/"
        return path or "/"

    def _user(self):
        return (self.headers.get("X-Trim-Username") or "").strip()

    def _is_admin(self):
        flag = (self.headers.get("X-Trim-Isadmin") or "").strip().lower()
        if flag in ("true", "1"):
            return True
        if flag in ("false", "0"):
            return False
        # 未经网关的本地直连（调试 / 命令行）视为管理员
        return True

    # ---- 路由 ----
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = self._path()
        app = self.server.app

        if path in STATIC_FILES:
            name, ctype = STATIC_FILES[path]
            if name == "index.html":
                html = render_index()
                if html is None:
                    self._error(500, "页面文件缺失：index.html")
                else:
                    self._send(200, html, ctype)
                return
            try:
                with open(os.path.join(WWW_DIR, name), "rb") as handle:
                    self._send(200, handle.read(), ctype)
            except OSError:
                self._error(500, "页面文件缺失：%s" % name)
            return

        if path == "/api/status":
            app.reload_config()
            self._json({"ok": True, "data": app.snapshot(self._user(), self._is_admin())})
            return

        if path == "/api/ping":
            self._json({"ok": True, "version": VERSION, "pid": os.getpid()})
            return

        if path == "/api/history":
            query = parse_qs(urlparse(self.path).query or "")
            limit = clamp_int((query.get("limit") or ["20"])[0], 1, MAX_HISTORY, 20)
            with app.state_lock:
                data = app.history[:limit]
            self._json({"ok": True, "data": data})
            return

        if path == "/api/log":
            query = parse_qs(urlparse(self.path).query or "")
            lines = (query.get("lines") or ["200"])[0]
            self._send(200, app.read_log(lines), "text/plain; charset=utf-8")
            return

        if path.startswith("/api/"):
            self._error(404, "接口不存在")
            return

        # 单页应用：其余路径回退到 index.html
        html = render_index()
        if html is None:
            self._error(404, "页面不存在")
        else:
            self._send(200, html, "text/html; charset=utf-8")

    def do_POST(self):
        path = self._path()
        app = self.server.app

        if not path.startswith("/api/"):
            self._error(404, "接口不存在")
            return

        if not self._is_admin():
            self._error(403, "仅管理员可以修改设置或执行清理")
            return

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > MAX_BODY:
            self._error(413, "请求内容过大")
            return
        raw = self.rfile.read(length) if length > 0 else b""
        payload = {}
        if raw:
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self._error(400, "请求内容不是合法的 JSON")
                return
            if not isinstance(payload, dict):
                self._error(400, "请求内容格式不正确")
                return

        if path == "/api/clean":
            if app.clean_lock.locked():
                self._error(409, "已有清理任务正在执行，请稍后再试")
                return
            entry = app.clean("manual")
            ok = entry.get("status") == "ok"
            self._json({"ok": ok, "entry": entry,
                        "message": entry.get("message", "")})
            return

        if path == "/api/config":
            raw_cfg = payload.get("config", payload)
            ok, warnings, message = app.save_config(raw_cfg)
            if not ok:
                self._error(500, message or "保存失败")
                return
            self._json({"ok": True, "config": app.config, "warnings": warnings})
            return

        self._error(404, "接口不存在")


if UnixStreamServer is not None:

    class ThreadingUnixHTTPServer(ThreadingMixIn, UnixStreamServer):
        daemon_threads = True
        allow_reuse_address = True

        def get_request(self):
            request, client_address = super(ThreadingUnixHTTPServer, self).get_request()
            return request, ("unix", 0)

else:  # pragma: no cover
    ThreadingUnixHTTPServer = None


def build_server(app):
    if SOCKET_PATH:
        try:
            if os.path.exists(SOCKET_PATH):
                os.unlink(SOCKET_PATH)
        except OSError:
            pass
        server = ThreadingUnixHTTPServer(SOCKET_PATH, Handler)
        try:
            os.chmod(SOCKET_PATH, 0o666)
        except OSError:
            pass
    else:
        port = int(LISTEN_PORT or 8899)
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.app = app
    return server


def main():
    app = App()
    app.log("服务启动 v%s，python=%s，socket=%s，配置=%s%s" % (
        VERSION, platform_python(), SOCKET_PATH or ("127.0.0.1:%s" % LISTEN_PORT),
        CONF_FILE, "（模拟模式）" if DRY_RUN else ""))
    try:
        app.log("当前内存：%s" % json.dumps(app.snapshot()["mem"], ensure_ascii=False))
    except Exception:
        pass

    server = build_server(app)
    thread = threading.Thread(target=app.scheduler_loop, name="scheduler")
    thread.daemon = True
    thread.start()

    def _shutdown(signum, _frame):
        app.log("收到信号 %s，准备退出" % signum)
        app.stop()
        threading.Thread(target=server.shutdown, daemon=True).start()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _shutdown)
        except (ValueError, OSError):
            pass

    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        app.stop()
        try:
            server.server_close()
        except Exception:
            pass
        if SOCKET_PATH:
            try:
                os.unlink(SOCKET_PATH)
            except OSError:
                pass
        app.log("服务已退出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
