"""
主体代码引自 Demon_Hunter 的CSDN博客, 博客URL:https://blog.csdn.net/zhuisui_woxin/article/details/84345036
"""

import ctypes
import sys
if sys.platform == "win32":
    import win32gui
    import win32ui
    import win32con
    import win32api
    import win32process
    import pywintypes
else:
    win32gui = win32ui = win32con = win32api = win32process = pywintypes = None
import numpy
from hshelm_operator.perception.print_info import *

from hshelm_operator.actuator.constants.constants import *

_IS_MACOS = sys.platform == "darwin"


HEARTHSTONE_BOX_TITLE_MARKERS = (
    "炉石传说盒子",
    "爐石戰記盒子",
)
HEARTHSTONE_BOX_EXECUTABLES = {"hsang.exe"}


def get_HS_hwnd():
    if _IS_MACOS:
        from hshelm_operator.core.adapters.platform.macos import get_hs_window_id
        return get_hs_window_id()
    hwnd = win32gui.FindWindow(None, "炉石传说")
    if hwnd != 0:
        return hwnd

    hwnd = win32gui.FindWindow(None, "《爐石戰記》")
    if hwnd != 0:
        return hwnd

    hwnd = win32gui.FindWindow(None, "Hearthstone")
    return hwnd


def get_battlenet_hwnd():
    if _IS_MACOS:
        from hshelm_operator.core.adapters.platform.macos import get_battlenet_window_id
        return get_battlenet_window_id()
    hwnd = win32gui.FindWindow(None, "战网")
    if hwnd != 0:
        return hwnd

    hwnd = win32gui.FindWindow(None, "Battle.net")
    return hwnd


def test_hs_available():
    return get_HS_hwnd() != 0


def get_window_process_name(hwnd):
    if _IS_MACOS:
        from hshelm_operator.core.adapters.platform.macos import get_window_process_name as _mac_proc_name
        return _mac_proc_name(int(hwnd or 0))
    process_handle = None
    try:
        _, process_id = win32process.GetWindowThreadProcessId(hwnd)
        access = win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ
        process_handle = win32api.OpenProcess(access, False, process_id)
        executable_path = win32process.GetModuleFileNameEx(process_handle, 0)
        return executable_path.rsplit("\\", 1)[-1]
    except (OSError, pywintypes.error):
        return ""
    finally:
        if process_handle:
            win32api.CloseHandle(process_handle)


def _default_window_title(hwnd):
    if win32gui is not None:
        return win32gui.GetWindowText(hwnd)
    if _IS_MACOS:
        from hshelm_operator.core.adapters.platform.macos import find_window_by_id
        info = find_window_by_id(int(hwnd or 0))
        return info.title if info is not None else ""
    return ""


def is_hearthstone_box_window(
        hwnd, title_func=None,
        process_name_func=get_window_process_name):
    if not hwnd:
        return False
    if title_func is None:
        title_func = _default_window_title
    try:
        title = title_func(hwnd) or ""
    except Exception:
        return False
    if any(marker in title for marker in HEARTHSTONE_BOX_TITLE_MARKERS):
        return True
    try:
        process_name = process_name_func(hwnd) or ""
    except Exception:
        return False
    return process_name.lower() in HEARTHSTONE_BOX_EXECUTABLES


def is_allowed_hearthstone_foreground(
        hearthstone_hwnd, foreground_hwnd=None,
        title_func=None,
        process_name_func=get_window_process_name):
    if _IS_MACOS and foreground_hwnd is None:
        from hshelm_operator.core.adapters.platform.macos import is_window_frontmost
        return is_window_frontmost(int(hearthstone_hwnd or 0))
    if foreground_hwnd is None:
        foreground_hwnd = win32gui.GetForegroundWindow()
    return (foreground_hwnd == hearthstone_hwnd
            or is_hearthstone_box_window(
                foreground_hwnd, title_func, process_name_func))


def is_hearthstone_input_ready(hearthstone_hwnd):
    return is_allowed_hearthstone_foreground(hearthstone_hwnd)


def point_targets_hearthstone(
        x, y, hearthstone_hwnd, window_from_point=None,
        root_window=None):
    if _IS_MACOS and window_from_point is None:
        from hshelm_operator.core.adapters.platform.macos import point_targets_window
        return point_targets_window(int(x), int(y), int(hearthstone_hwnd or 0))
    if window_from_point is None:
        window_from_point = win32gui.WindowFromPoint
    if root_window is None:
        root_window = lambda hwnd: win32gui.GetAncestor(hwnd, win32con.GA_ROOT)
    try:
        hit_window = window_from_point((int(x), int(y)))
        return root_window(hit_window) == root_window(hearthstone_hwnd)
    except Exception:
        return False


def move_window_foreground(hwnd, name=""):
    if not hwnd:
        return False
    if _IS_MACOS:
        from hshelm_operator.core.adapters.platform.macos import activate_window
        return activate_window(int(hwnd))
    try:
        if hasattr(win32gui, "IsWindow") and not win32gui.IsWindow(hwnd):
            return False
        fg_hwnd = win32gui.GetForegroundWindow()
        is_iconic = bool(
            hasattr(win32gui, "IsIconic") and win32gui.IsIconic(hwnd))
        is_visible = bool(
            not hasattr(win32gui, "IsWindowVisible")
            or win32gui.IsWindowVisible(hwnd))
        if fg_hwnd == hwnd and is_visible and not is_iconic:
            return True

        if is_iconic or not is_visible:
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)

        cur_tid = win32api.GetCurrentThreadId()
        fg_tid = 0
        attached = False
        if fg_hwnd:
            try:
                fg_tid, _ = win32process.GetWindowThreadProcessId(fg_hwnd)
            except Exception:
                fg_tid = 0
        try:
            if fg_tid and cur_tid and fg_tid != cur_tid:
                try:
                    win32process.AttachThreadInput(cur_tid, fg_tid, True)
                    attached = True
                except Exception:
                    attached = False
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
        finally:
            if attached:
                try:
                    win32process.AttachThreadInput(cur_tid, fg_tid, False)
                except Exception:
                    pass
    except Exception as e:
        if name != "":
            warn_print(f"Open {name}: {e}")
        else:
            warn_print(e)
        return False
    try:
        return bool(win32gui.GetForegroundWindow() == hwnd)
    except Exception:
        return False


def focus_hearthstone_if_present() -> bool:
    """炉石窗口已出现时把它切到前台（没出现就什么都不做）。

    重启/拉起炉石后，游戏窗口常常在战网或其它窗口**底层**；此时脚本的点击
    会落到别的窗口上（表现就是「点不着」）。这个函数只聚焦，不点战网、
    不启动进程，适合在等待窗口/主界面的轮询里反复调用。
    """
    hwnd = get_HS_hwnd()
    if not hwnd:
        return False
    move_window_foreground(hwnd, "炉石传说")
    return True


def max_diff(img, pixel_list):
    ans = 0
    for pair in pixel_list:
        diff = abs(int(img[pair[0]][pair[1]][1]) -
                   int(img[pair[0]][pair[1]][0]))
        ans = max(ans, diff)
        # print(img[pair[0]][pair[1]])

    return ans


def _cleanup_bitblt(hwin, hwndDC, mfcDC, saveDC, saveBitMap, old_bitmap=None):
    """按 Win32 GDI 顺序安全释放抓图资源：先恢复旧位图，再 DeleteObject。"""
    if saveDC is not None and old_bitmap is not None:
        try:
            saveDC.SelectObject(old_bitmap)
        except Exception:
            pass
    if saveBitMap is not None:
        try:
            win32gui.DeleteObject(saveBitMap.GetHandle())
        except Exception:
            pass
    if saveDC is not None:
        try:
            saveDC.DeleteDC()
        except Exception:
            pass
    if mfcDC is not None:
        try:
            mfcDC.DeleteDC()
        except Exception:
            pass
    if hwin is not None and hwndDC is not None:
        try:
            win32gui.ReleaseDC(hwin, hwndDC)
        except Exception:
            pass


# ---------------------------------------------------------------- 透明模式抓屏
PW_CLIENTONLY = 0x00000001
PW_RENDERFULLCONTENT = 0x00000002

_TRANSPARENT_MODE = False
_TRANSPARENT_CACHE = {"value": None, "at": 0.0}


def set_transparent_mode(enabled: bool) -> None:
    """切换抓屏模式（透明开 → PrintWindow；关 → 桌面 BitBlt）。"""
    global _TRANSPARENT_MODE
    _TRANSPARENT_MODE = bool(enabled)
    _TRANSPARENT_CACHE["value"] = None


def transparent_mode() -> bool:
    return bool(_TRANSPARENT_MODE)


def effective_transparent() -> bool:
    """实际生效的判定：内存标志 OR ui_config 持久值（opacity < 255）。"""
    global _TRANSPARENT_CACHE
    if _TRANSPARENT_MODE:
        return True
    import time

    now = time.time()
    cached = _TRANSPARENT_CACHE
    if cached["value"] is not None and now - cached["at"] < 2.0:
        return bool(cached["value"])
    value = False
    try:
        from hshelm_operator.perception import config as _config


        gw = _config.game_window_settings()
        value = int(gw.get("opacity", 255)) < 255
    except Exception:
        value = False
    _TRANSPARENT_CACHE = {"value": value, "at": now}
    return value


def _printwindow_client_region(region):
    """按屏幕坐标 region 抓炉石客户区（PrintWindow 全内容）→ (h, w, 4)。"""
    hwnd = hwndDC = mfcDC = saveDC = saveBitMap = old_bitmap = None
    try:
        left, top, right, bottom = (int(v) for v in region)
        width, height = right - left, bottom - top
        if width <= 0 or height <= 0:
            return None

        from hshelm_operator.viewport.hs_window import hearthstone_hwnd

        hwnd = hearthstone_hwnd()
        if not hwnd:
            return None

        try:
            import time

            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
                time.sleep(0.35)
        except Exception:
            pass

        cl, ct, cr, cb = win32gui.GetClientRect(hwnd)
        sx0, sy0 = win32gui.ClientToScreen(hwnd, (0, 0))
        client_w = int(cr) - int(cl)
        client_h = int(cb) - int(ct)
        if client_w <= 0 or client_h <= 0:
            return None

        hwndDC = win32gui.GetWindowDC(hwnd)
        mfcDC = win32ui.CreateDCFromHandle(hwndDC)
        saveDC = mfcDC.CreateCompatibleDC()
        saveBitMap = win32ui.CreateBitmap()
        saveBitMap.CreateCompatibleBitmap(mfcDC, client_w, client_h)
        old_bitmap = saveDC.SelectObject(saveBitMap)

        result = ctypes.windll.user32.PrintWindow(
            hwnd, saveDC.GetSafeHdc(), PW_CLIENTONLY | PW_RENDERFULLCONTENT
        )
        if not result:
            result = ctypes.windll.user32.PrintWindow(
                hwnd, saveDC.GetSafeHdc(), PW_CLIENTONLY
            )
        if not result:
            return None

        signed = saveBitMap.GetBitmapBits(True)
        frame = numpy.frombuffer(signed, dtype='uint8').reshape(
            (client_h, client_w, 4)
        )
        r_left = max(left, sx0)
        r_top = max(top, sy0)
        r_right = min(right, sx0 + client_w)
        r_bottom = min(bottom, sy0 + client_h)
        if r_right - r_left <= 0 or r_bottom - r_top <= 0:
            return None
        return numpy.ascontiguousarray(
            frame[(r_top - sy0):(r_bottom - sy0), (r_left - sx0):(r_right - sx0)]
        )
    except Exception:
        return None
    finally:
        _cleanup_bitblt(hwnd, hwndDC, mfcDC, saveDC, saveBitMap, old_bitmap)


def grab_region_bgr(region):
    """统一区域抓图（BGR 3 通道）：macOS 走 mss Retina 归一，Win 透明走 PrintWindow。"""
    if _IS_MACOS:
        from hshelm_operator.core.adapters.platform.macos import grab_screen_region_bgr
        return grab_screen_region_bgr(tuple(int(v) for v in region))
    if effective_transparent():
        frame = _printwindow_client_region(region)
        if frame is not None:
            return numpy.ascontiguousarray(frame[:, :, :3])
    import cv2
    from PIL import ImageGrab

    with ImageGrab.grab(
        bbox=tuple(int(v) for v in region), all_screens=True
    ) as shot:
        rgb = numpy.asarray(shot)
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def grab_region_rgb(region):
    """统一区域抓图（RGB 3 通道）：macOS 走 mss Retina 归一，Win 透明走 PrintWindow。"""
    if _IS_MACOS:
        from hshelm_operator.core.adapters.platform.macos import grab_screen_region_rgb
        return grab_screen_region_rgb(tuple(int(v) for v in region))
    if effective_transparent():
        frame = _printwindow_client_region(region)
        if frame is not None:
            import cv2

            return numpy.ascontiguousarray(
                cv2.cvtColor(frame[:, :, :3], cv2.COLOR_BGR2RGB)
            )
    from PIL import ImageGrab

    with ImageGrab.grab(
        bbox=tuple(int(v) for v in region), all_screens=True
    ) as shot:
        return numpy.asarray(shot)


def _bitblt_region(region):
    """桌面 DC 子区域 BitBlt → (h, w, 4) ndarray；macOS 走 mss + BGRA 封装。"""
    if _IS_MACOS:
        try:
            import cv2
            from hshelm_operator.core.adapters.platform.macos import grab_screen_region_bgr
            bgr = grab_screen_region_bgr(tuple(int(v) for v in region))
            return cv2.cvtColor(bgr, cv2.COLOR_BGR2BGRA)
        except Exception:
            return None
    hwin = hwndDC = mfcDC = saveDC = saveBitMap = old_bitmap = None
    try:
        left, top, right, bottom = (int(v) for v in region)
        width, height = right - left, bottom - top
        if width <= 0 or height <= 0:
            return None
        hwin = win32gui.GetDesktopWindow()
        hwndDC = win32gui.GetWindowDC(hwin)
        mfcDC = win32ui.CreateDCFromHandle(hwndDC)
        saveDC = mfcDC.CreateCompatibleDC()
        saveBitMap = win32ui.CreateBitmap()
        saveBitMap.CreateCompatibleBitmap(mfcDC, width, height)
        old_bitmap = saveDC.SelectObject(saveBitMap)
        saveDC.BitBlt((0, 0), (width, height), mfcDC, (left, top),
                      win32con.SRCCOPY)
        signedIntsArray = saveBitMap.GetBitmapBits(True)
        frame = numpy.frombuffer(signedIntsArray, dtype='uint8')
        frame.shape = (height, width, 4)
        return frame
    except Exception:
        return None
    finally:
        _cleanup_bitblt(hwin, hwndDC, mfcDC, saveDC, saveBitMap, old_bitmap)


def catch_screen(name=None, frame_grabber=None, region=None):
    """Capture the visible desktop at its real size.

    The optional grabber makes screenshot behavior testable without reading
    or changing the user's desktop.

    region（可选）：只抓这块**屏幕坐标**矩形，返回 (region_h, region_w, 4) 的
    ndarray —— 省掉整屏传输，也给"只关心炉石客户区"的调用方一个明确的坐标系。
    region 为 None 时抓整屏（旧行为）。

    **窗口移动的原子性**：抓一帧约 100ms，这期间窗口若被拖动，抓到的画面与
    几何就对不上。传 region 时走 `display_mapping.capture_region`，它会复测
    窗口是否又动过并在必要时重抓（见那里的说明）。
    """
    if frame_grabber is not None:
        return frame_grabber()
    # 第一个参数是类名，第二个参数是窗口名字
    # hwnd -> Handle to a Window !
    # 如果找不到对应名字的窗口，返回0
    if name is not None:
        if _IS_MACOS:
            hwnd = get_HS_hwnd()
        else:
            hwnd = win32gui.FindWindow(None, name)
    else:
        hwnd = get_HS_hwnd()

    if hwnd == 0:
        return

    if region is not None:
        # 让跟踪器开始工作：窗口一动，下面的换算与重抓立刻跟上。
        try:
            from hshelm_operator.viewport import window_tracker

            window_tracker.ensure_started(hwnd)
        except Exception:
            pass
        try:
            from hshelm_operator.viewport.display_mapping import capture_region
            is_trans = (not _IS_MACOS) and effective_transparent()
            grabber = _printwindow_client_region if is_trans else _bitblt_region
            frame, _mapping = capture_region(hwnd, grabber=grabber)
            if frame is not None:
                return frame
            if is_trans:
                try:
                    from hshelm_operator.viewport.hs_window import get_window_opacity
                    alpha = get_window_opacity(int(hwnd))
                    if alpha is not None and alpha < 255:
                        return None
                except Exception:
                    pass
        except Exception:
            pass
        # 原子抓取不可用时退回单次 BitBlt（行为与改造前一致）。
        return _bitblt_region(region)

    if _IS_MACOS:
        from hshelm_operator.core.adapters.platform.macos import desktop_bounds_macos
        return _bitblt_region(desktop_bounds_macos())

    from hshelm_operator.viewport.display_mapping import monitor_bounds_for_window

    mon_left, mon_top, mon_right, mon_bottom = monitor_bounds_for_window(hwnd)
    width = max(1, int(mon_right) - int(mon_left))
    height = max(1, int(mon_bottom) - int(mon_top))
    # 返回句柄窗口的设备环境，覆盖整个窗口，包括非客户区，标题栏，菜单，边框 DC device context
    hwin = hwndDC = mfcDC = saveDC = saveBitMap = old_bitmap = None
    try:
        hwin = win32gui.GetDesktopWindow()

        hwndDC = win32gui.GetWindowDC(hwin)
        # 创建设备描述表
        mfcDC = win32ui.CreateDCFromHandle(hwndDC)
        # 创建内存设备描述表
        saveDC = mfcDC.CreateCompatibleDC()
        # 创建位图对象准备保存图片
        saveBitMap = win32ui.CreateBitmap()
        # 为bitmap开辟存储空间
        saveBitMap.CreateCompatibleBitmap(mfcDC, width, height)
        # 将截图保存到saveBitMap中
        old_bitmap = saveDC.SelectObject(saveBitMap)
        # 保存bitmap到内存设备描述表（支持多屏副屏非零原点）
        saveDC.BitBlt((0, 0), (width, height), mfcDC, (int(mon_left), int(mon_top)), win32con.SRCCOPY)

        signedIntsArray = saveBitMap.GetBitmapBits(True)
    finally:
        # 内存释放：先恢复旧位图，再销毁位图/DC
        _cleanup_bitblt(hwin, hwndDC, mfcDC, saveDC, saveBitMap, old_bitmap)

    im_opencv = numpy.frombuffer(signedIntsArray, dtype='uint8')
    im_opencv.shape = (height, width, 4)

    return im_opencv


# get_state 的像素判定点：**客户区相对坐标**（基准 1920×1080）。
# 画在 region_overlay 上时同样按这个口径（见 screen_regions.STATE_PROBE_POINTS）。
STATE_PROBE_POINTS = ((1090, 1070), (705, 305), (860, 960))


def _frame_size(im_opencv):
    """(height, width)：兼容 ndarray 与嵌套 list（后者仅测试用）。"""
    try:
        height, width = im_opencv.shape[0], im_opencv.shape[1]
        return int(height), int(width)
    except AttributeError:
        return len(im_opencv), (len(im_opencv[0]) if len(im_opencv) else 0)


def _pixel(im_opencv, x, y):
    """安全取像素（越界返回 None），避免换算出错时抛 IndexError 打断主循环。"""
    try:
        height, width = _frame_size(im_opencv)
        if not (0 <= x < width and 0 <= y < height):
            return None
        pixel = im_opencv[y][x]
        return [int(v) for v in pixel[:3]]
    except Exception:
        return None


def probe_pixels(im_opencv, mapping):
    """把三个判定点换算成这张抓图里的索引位置。

    抓图是炉石客户区时，客户区相对坐标要按客户区尺寸等比换算后索引；拿不到
    客户区（mapping 为 None）或退回整屏抓图时，直接用屏幕坐标索引（旧行为）。
    """
    height, width = _frame_size(im_opencv)
    if mapping is None:
        return list(STATE_PROBE_POINTS)
    client_width, client_height = mapping.width or 1, mapping.height or 1
    scale_x, scale_y = width / client_width, height / client_height
    return [(int(px * scale_x), int(py * scale_y)) for px, py in STATE_PROBE_POINTS]


def get_state():
    hwnd = get_HS_hwnd()
    if hwnd == 0:
        return FSM_LEAVE_HS

    if not _IS_MACOS and win32gui is not None:
        try:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
                import time as _time
                _time.sleep(0.35)
        except Exception:
            pass

    # 窗口位置实时跟踪：窗口一动，下面取的几何与抓图立刻跟上（钩子不可用时
    # 由 display_mapping 的轮询兜底）。
    try:
        from hshelm_operator.viewport import window_tracker

        window_tracker.ensure_started(hwnd)
    except Exception:
        pass

    from hshelm_operator.viewport.display_mapping import display_mapping
    mapping = display_mapping(hwnd)

    # 只抓炉石客户区：判定点按客户区尺寸换算后索引，不受整屏分辨率与窗口位置
    # 影响。拿不到客户区（炉石最小化等）时退回整屏 + 屏幕坐标（旧行为）。
    if mapping is not None:
        im_opencv = catch_screen(region=mapping.client_box)
    else:
        im_opencv = catch_screen()

    if im_opencv is None:
        return FSM_BATTLING

    main_point, alt_point, mulligan_point = probe_pixels(im_opencv, mapping)
    main_pixel = _pixel(im_opencv, *main_point)      # 主界面/选英雄/匹配判定点
    alt_pixel = _pixel(im_opencv, *alt_point)        # 主界面判定点（备用）
    mulligan_pixel = _pixel(im_opencv, *mulligan_point)  # 选牌界面判定点

    # print("当前定位点------------")
    # print(main_pixel)
    # 先y轴再z轴
    if main_pixel in ([23, 52, 105], [20, 51, 104]) or \
            alt_pixel == [21, 43, 95]:   # 万圣节主界面会变
        return FSM_MAIN_MENU
    if main_pixel == [8, 18, 24]:
        return FSM_CHOOSING_HERO
    if main_pixel == [17, 18, 19]:
        return FSM_MATCHING
    if mulligan_pixel == [71, 71, 71]:
        return FSM_CHOOSING_CARD

    # 界面识别（只认文字）兜底：只有上面那些像素判定**都没命中**时才多给一次机会，
    # 所以对已经能认的（选牌/匹配）是纯加法。需要它的原因很具体：那三个判定点全
    # 落在**背景**上（换皮肤就废，注释里就写着"万圣节主界面会变"），用户反馈的
    # 主界面截图实测三个点一个都不匹配 → 一直被当成"对战中"；而按钮上的字没变。
    # 识别不出来 / 任何异常 → 原样退回 FSM_BATTLING（行为与改造前一致）。
    ui = _identify_ui(im_opencv, mapping)
    if ui:
        if ui["state"] == "deck_select":
            return FSM_CHOOSING_HERO
        if ui["state"] == "main_menu":
            return FSM_MAIN_MENU

    return FSM_BATTLING


def _identify_ui(frame, mapping):
    """让 battle_entry 认一次界面；不可用/任何异常一律返回 None（退回像素判定）。"""
    try:
        from hshelm_operator.actuator import battle_entry

        return battle_entry.identify_from_capture(frame, mapping)
    except Exception:
        return None


# def image_hash(img):
#     img = Image.fromarray(img)
#     return imagehash.phash(img)
#
#
# def hash_diff(str1, str2):
#     return bin(int(str1, 16) ^ int(str2, 16))[2:].count("1")


def terminate_HS():
    if _IS_MACOS:
        try:
            import psutil
            for proc in psutil.process_iter(["name"]):
                name = str(proc.info.get("name") or "").strip().lower()
                if not name or "hearthpilot-client" in name or "hearthstonehelm" in name or "hearthhelm" in name or "炉石星舵" in name:
                    continue
                if name.removesuffix(".exe").removesuffix(".app") in ("hearthstone", "炉石传说"):
                    try:
                        proc.terminate()
                    except Exception:
                        pass
        except Exception:
            pass
        return
    hwnd = get_HS_hwnd()
    if hwnd == 0:
        return
    _, process_id = win32process.GetWindowThreadProcessId(hwnd)
    handle = win32api.OpenProcess(win32con.PROCESS_TERMINATE, 0, process_id)
    win32api.TerminateProcess(handle, 0)
    win32api.CloseHandle(handle)
