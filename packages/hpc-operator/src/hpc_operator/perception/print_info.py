# -*- coding: utf-8 -*-
"""Legacy print helpers bridged onto unified stdlib logging."""

from __future__ import annotations

import time
from hpc_operator.actuator.constants.constants import *  # noqa: F401,F403
from hpc_operator.perception import hs_logging


error_file_handle = None
warn_file_handle = None
debug_file_handle = None
sys_file_handle = None
info_file_handle = None

_LOGGER = hs_logging.get_logger("hslegend.legacy")


def print_info_init():
    hs_logging.configure_logging()


def print_info_close():
    hs_logging.flush_runtime_log()


def current_time():
    return time.strftime("%H:%M:%S", time.localtime())


def _clean_msg(msg) -> str:
    raw = str(msg)
    cleaned = hs_logging.strip_log_prefixes(raw)
    return cleaned if cleaned else raw


def error_print(error_str):
    if ERROR_PRINT:
        print(f"[{current_time()} ERROR] {_clean_msg(error_str)}")


def warn_print(warn_str):
    if WARN_PRINT:
        print(f"[{current_time()} WARN] {_clean_msg(warn_str)}")


def debug_print(debug_str=""):
    if DEBUG_PRINT:
        print(f"[{current_time()} DEBUG] {_clean_msg(debug_str)}")


def sys_print(sys_str):
    if SYS_PRINT:
        print(f"[{current_time()} SYS] {_clean_msg(sys_str)}")


def info_print(info_str):
    if INFO_PRINT:
        print(f"[{current_time()} INFO] {_clean_msg(info_str)}")
