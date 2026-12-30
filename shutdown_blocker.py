"""Evita que Windows se apague a mitad de una copia."""

import ctypes
import ctypes.wintypes
import threading


class ShutdownBlocker:
    """
    Bloquea el apagado/reinicio de Windows mientras el backup está en curso.
    Usa ShutdownBlockReasonCreate (ventana oculta) igual que Windows Update.
    """

    _WM_CLOSE           = 0x0010
    _WM_DESTROY         = 0x0002
    _WM_QUERYENDSESSION = 0x0011
    _WM_ENDSESSION      = 0x0016

    def __init__(self, reason: str = "Copia de seguridad en curso. Se apagará al terminar…",
                 on_query=None):
        """Con 'on_query' solo bloquea si hace falta: se llama cuando Windows pregunta si puede
        cerrar, y retorna el motivo para esperar o None. Tiene que contestar al momento."""
        self._reason = reason
        self._on_query = on_query
        self._hwnd: int | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._allow_shutdown = False

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3)

    def stop(self):
        """Libera el bloqueo y deja que Windows proceda con el apagado."""
        self._allow_shutdown = True
        if self._hwnd:
            ctypes.windll.user32.ShutdownBlockReasonDestroy(self._hwnd)
            ctypes.windll.user32.PostMessageW(self._hwnd, self._WM_CLOSE, 0, 0)
        if self._thread:
            self._thread.join(timeout=2)
        self._hwnd = None

    def _run(self):
        wt = ctypes.wintypes
        user32   = ctypes.WinDLL("user32")
        kernel32 = ctypes.WinDLL("kernel32")

        WNDPROCTYPE = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM,
        )
        # Sin estos tipos, en 64 bits los punteros de lparam no caben en un int, la
        # llamada falla y la ventana no llega a crearse: el bloqueo no hacia nada.
        user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.CreateWindowExW.restype = wt.HWND
        user32.CreateWindowExW.argtypes = [
            wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
        user32.ShutdownBlockReasonCreate.argtypes = [wt.HWND, wt.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wt.HMODULE
        kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
        user32.UnregisterClassW.argtypes = [wt.LPCWSTR, wt.HINSTANCE]

        _self = self

        def wnd_proc(hwnd, msg, wparam, lparam):
            if msg == _self._WM_QUERYENDSESSION:
                if _self._allow_shutdown:
                    return 1
                if _self._on_query:
                    try:
                        reason = _self._on_query()
                    except Exception:
                        reason = None
                    if not reason:
                        return 1
                    user32.ShutdownBlockReasonCreate(hwnd, reason)
                return 0
            if msg == _self._WM_ENDSESSION:
                if wparam:
                    user32.PostQuitMessage(0)
                return 0
            if msg == _self._WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        wnd_proc_cb = WNDPROCTYPE(wnd_proc)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [
                ("style",         ctypes.c_uint),
                ("lpfnWndProc",   WNDPROCTYPE),
                ("cbClsExtra",    ctypes.c_int),
                ("cbWndExtra",    ctypes.c_int),
                ("hInstance",     wt.HANDLE),
                ("hIcon",         wt.HANDLE),
                ("hCursor",       wt.HANDLE),
                ("hbrBackground", wt.HANDLE),
                ("lpszMenuName",  wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR),
            ]

        hInstance  = kernel32.GetModuleHandleW(None)
        class_name = "BackupToolShutdownBlocker"

        wc = WNDCLASSW()
        wc.lpfnWndProc   = wnd_proc_cb
        wc.hInstance     = hInstance
        wc.lpszClassName = class_name
        user32.RegisterClassW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(
            0, class_name, "BackupTool",
            0, 0, 0, 0, 0,
            None, None, hInstance, None,
        )

        if hwnd:
            self._hwnd = hwnd
            if not self._on_query:
                user32.ShutdownBlockReasonCreate(hwnd, self._reason)

        self._ready.set()

        # Bucle de mensajes de Windows
        class MSG(ctypes.Structure):
            _fields_ = [
                ("hwnd",    wt.HWND),
                ("message", wt.UINT),
                ("wParam",  wt.WPARAM),
                ("lParam",  wt.LPARAM),
                ("time",    wt.DWORD),
                ("pt",      ctypes.c_long * 2),
            ]

        msg = MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        user32.UnregisterClassW(class_name, hInstance)
