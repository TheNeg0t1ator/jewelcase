"""Windows print dialog for a one-page A4 PDF, printed at exactly 100% scale.

The GUI runs this as a separate process:  python printing.py <file.pdf> [hwnd]
It shows the standard print dialog, prints through GDI (no PDF reader needed)
and writes the outcome to stdout.
"""
import ctypes
import sys
from ctypes import wintypes as W

from PIL import Image, ImageWin

try:
    import pymupdf
except ImportError:
    import fitz as pymupdf

gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
comdlg32 = ctypes.WinDLL("comdlg32")
kernel32 = ctypes.WinDLL("kernel32")

PD_NOSELECTION, PD_NOPAGENUMS, PD_RETURNDC = 0x4, 0x8, 0x100
PD_USEDEVMODECOPIESANDCOLLATE, PD_HIDEPRINTTOFILE = 0x40000, 0x100000
DMPAPER_A4, DMORIENT_PORTRAIT = 9, 1
DM_ORIENTATION, DM_PAPERSIZE, DM_SCALE = 0x1, 0x2, 0x10
LOGPIXELSX, LOGPIXELSY, PHYSICALOFFSETX, PHYSICALOFFSETY = 88, 90, 112, 113


class PRINTDLG(ctypes.Structure):
    _fields_ = [
        ("lStructSize", W.DWORD), ("hwndOwner", W.HWND), ("hDevMode", W.HGLOBAL), ("hDevNames", W.HGLOBAL),
        ("hDC", W.HDC), ("Flags", W.DWORD), ("nFromPage", W.WORD), ("nToPage", W.WORD), ("nMinPage", W.WORD),
        ("nMaxPage", W.WORD), ("nCopies", W.WORD), ("hInstance", W.HINSTANCE), ("lCustData", W.LPARAM),
        ("lpfnPrintHook", ctypes.c_void_p), ("lpfnSetupHook", ctypes.c_void_p),
        ("lpPrintTemplateName", W.LPCWSTR), ("lpSetupTemplateName", W.LPCWSTR),
        ("hPrintTemplate", W.HGLOBAL), ("hSetupTemplate", W.HGLOBAL),
    ]


class DEVMODE_HEAD(ctypes.Structure):  # start of DEVMODEW; the rest stays untouched
    _fields_ = [
        ("dmDeviceName", W.WCHAR * 32), ("dmSpecVersion", W.WORD), ("dmDriverVersion", W.WORD),
        ("dmSize", W.WORD), ("dmDriverExtra", W.WORD), ("dmFields", W.DWORD),
        ("dmOrientation", ctypes.c_short), ("dmPaperSize", ctypes.c_short),
        ("dmPaperLength", ctypes.c_short), ("dmPaperWidth", ctypes.c_short), ("dmScale", ctypes.c_short),
    ]


class DOCINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_int), ("lpszDocName", W.LPCWSTR), ("lpszOutput", W.LPCWSTR),
                ("lpszDatatype", W.LPCWSTR), ("fwType", W.DWORD)]


comdlg32.PrintDlgW.argtypes = [ctypes.POINTER(PRINTDLG)]
kernel32.GlobalLock.argtypes, kernel32.GlobalLock.restype = [W.HGLOBAL], ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [W.HGLOBAL]
kernel32.GlobalFree.argtypes = [W.HGLOBAL]
gdi32.ResetDCW.argtypes, gdi32.ResetDCW.restype = [W.HDC, ctypes.c_void_p], W.HDC
gdi32.GetDeviceCaps.argtypes = [W.HDC, ctypes.c_int]
gdi32.StartDocW.argtypes = [W.HDC, ctypes.POINTER(DOCINFO)]
for _f in (gdi32.StartPage, gdi32.EndPage, gdi32.EndDoc, gdi32.DeleteDC):
    _f.argtypes = [W.HDC]


def draw_on_dc(hdc, pdf_bytes, output_file=None):
    """Print page 1 of the PDF on a printer device context at true A4 size."""
    dpi_x, dpi_y = gdi32.GetDeviceCaps(hdc, LOGPIXELSX), gdi32.GetDeviceCaps(hdc, LOGPIXELSY)
    # The drawing origin is the printable area's corner; shift back to the paper's corner.
    off_x, off_y = gdi32.GetDeviceCaps(hdc, PHYSICALOFFSETX), gdi32.GetDeviceCaps(hdc, PHYSICALOFFSETY)

    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    pix = doc[0].get_pixmap(dpi=min(dpi_x, dpi_y, 450))
    page = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    doc.close()

    width, height = round(210 / 25.4 * dpi_x), round(297 / 25.4 * dpi_y)
    info = DOCINFO(ctypes.sizeof(DOCINFO), "Jewelcase insert", output_file, None, 0)
    if gdi32.StartDocW(hdc, ctypes.byref(info)) <= 0:
        raise OSError("The printer refused to start the job.")
    gdi32.StartPage(hdc)
    ImageWin.Dib(page).draw(hdc, (-off_x, -off_y, width - off_x, height - off_y))
    gdi32.EndPage(hdc)
    gdi32.EndDoc(hdc)


def print_with_dialog(pdf_bytes, owner_hwnd=0):
    """Show the print dialog. Returns the printer name, or None if cancelled."""
    pd = PRINTDLG()
    pd.lStructSize = ctypes.sizeof(PRINTDLG)
    pd.hwndOwner = owner_hwnd or None
    pd.Flags = (PD_RETURNDC | PD_NOSELECTION | PD_NOPAGENUMS | PD_USEDEVMODECOPIESANDCOLLATE
                | PD_HIDEPRINTTOFILE)
    pd.nCopies = 1
    if not comdlg32.PrintDlgW(ctypes.byref(pd)):
        code = comdlg32.CommDlgExtendedError()
        if code:
            raise OSError("Print dialog failed (error 0x%04x)." % code)
        return None
    try:
        name = "the printer"
        ptr = kernel32.GlobalLock(pd.hDevMode) if pd.hDevMode else None
        if ptr:  # whatever was chosen in the dialog, the page must be A4 portrait at 100%
            dm = DEVMODE_HEAD.from_address(ptr)
            name = dm.dmDeviceName
            dm.dmPaperSize, dm.dmOrientation, dm.dmScale = DMPAPER_A4, DMORIENT_PORTRAIT, 100
            dm.dmFields |= DM_PAPERSIZE | DM_ORIENTATION | DM_SCALE
            applied = gdi32.ResetDCW(pd.hDC, ptr)
            kernel32.GlobalUnlock(pd.hDevMode)
            if not applied:
                raise OSError("The printer did not accept A4 portrait.")
        draw_on_dc(pd.hDC, pdf_bytes)
        return name
    finally:
        gdi32.DeleteDC(pd.hDC)
        for handle in (pd.hDevMode, pd.hDevNames):
            if handle:
                kernel32.GlobalFree(handle)


if __name__ == "__main__":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # crisp dialog on scaled screens
    except Exception:
        pass
    try:
        with open(sys.argv[1], "rb") as f:
            data = f.read()
        printer = print_with_dialog(data, int(sys.argv[2]) if len(sys.argv) > 2 else 0)
    except Exception as e:
        sys.exit(str(e))
    print(printer or "")
