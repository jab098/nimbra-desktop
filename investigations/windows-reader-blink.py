"""Record stock Nimbra's demo mail, with native input and desktop pixels."""
import ctypes
import ctypes.wintypes as wt
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import shutil
import threading
import time
import urllib.request
from PIL import ImageGrab, ImageStat

out = Path('observations').resolve()
out.mkdir(exist_ok=True)
exe = Path(sys.argv[1]).resolve()
user = ctypes.windll.user32
user.SetProcessDPIAware()
user.GetForegroundWindow.restype = wt.HWND
user.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user.IsWindowVisible.argtypes = [wt.HWND]
user.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user.SetForegroundWindow.argtypes = [wt.HWND]
user.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user.GetWindowRgnBox.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
callback_type = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
user.EnumWindows.argtypes = [callback_type, wt.LPARAM]
user.EnumChildWindows.argtypes = [wt.HWND, callback_type, wt.LPARAM]

def wait_for(test, label, timeout=30):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if result := test():
            return result
        time.sleep(.1)
    raise RuntimeError('Timed out: ' + label)

def pid(hwnd):
    value = wt.DWORD()
    user.GetWindowThreadProcessId(hwnd, ctypes.byref(value))
    return value.value

def rectangle(hwnd):
    r = wt.RECT()
    user.GetWindowRect(hwnd, ctypes.byref(r))
    return [r.left, r.top, r.right, r.bottom]

def windows(root=None):
    found = []
    @callback_type
    def visit(hwnd, _):
        found.append(hwnd)
        return True
    if root is None:
        user.EnumWindows(visit, 0)
    else:
        user.EnumChildWindows(root, visit, 0)
    return found

def window_of(proc):
    candidates = []
    for hwnd in windows():
        if pid(hwnd) == proc.pid and user.IsWindowVisible(hwnd):
            x,y,r,b = rectangle(hwnd)
            if r-x > 440 and b-y > 330:
                candidates.append(((r-x)*(b-y), hwnd))
    return max(candidates)[1] if candidates else None

def views(root):
    result = []
    for hwnd in windows(root):
        buff = ctypes.create_unicode_buffer(128)
        user.GetClassNameW(hwnd, buff, len(buff))
        if buff.value != 'WRY_WEBVIEW':
            continue
        r = wt.RECT()
        region = user.GetWindowRgnBox(hwnd, ctypes.byref(r))
        result.append(dict(hwnd=hwnd, rect=rectangle(hwnd), visible=bool(user.IsWindowVisible(hwnd)),
                           region=region, clip=[r.left,r.top,r.right,r.bottom]))
    return result

def capture(root):
    x,y,r,b = rectangle(root)
    return ImageGrab.grab().convert('RGB').crop((x,y,r,b))

def wheel(delta):
    user.mouse_event(0x0800,0,0,delta & 0xffffffff,0)

def sequence(root, directory, x, y, schedule, end):
    directory.mkdir()
    user.SetCursorPos(x,y)
    # Reset the conversation to its top and allow the snapshot to settle.
    for _ in range(10):
        wheel(120)
        time.sleep(.035)
    time.sleep(1.0)
    start = time.perf_counter()
    def send():
        for at, delta in schedule:
            time.sleep(max(0, start + at - time.perf_counter()))
            wheel(delta)
    sender = threading.Thread(target=send)
    sender.start()
    frames = []
    while time.perf_counter()-start < end:
        t = time.perf_counter()-start
        im = capture(root)
        info = views(root)
        path = directory / f'{len(frames):04d}.jpg'
        im.save(path, quality=92)
        frames.append(dict(t=round(t,4), epoch_ms=int(time.time()*1000), file=path.name, views=info))
        time.sleep(max(0, start+len(frames)/30-time.perf_counter()))
    sender.join()
    (directory/'trace.json').write_text(json.dumps(dict(input=schedule,frames=frames),indent=2))
    print(directory.name, len(frames), 'frames', flush=True)

def run(label, native=False, images=True, live=False):
    run_dir = out / label
    run_dir.mkdir()
    profile = Path(tempfile.mkdtemp(prefix='nimbra-reader-dummy-'))
    env = dict(os.environ, NIMBRA_HOME=str(profile), NIMBRA_DEMO='1',
               NIMBRA_OPEN='5', NIMBRA_SCROLLBARS='1', NIMBRA_SIDEBAR='closed',
               NIMBRA_LIST='closed', NIMBRA_LOG='1')
    env.pop('NIMBRA_THEME',None)
    env['NIMBRA_PROBE_RECEIPT'] = 'images' if images else 'no-images'
    if native:
        env['NIMBRA_READER']='1'
    if live:
        env['NIMBRA_PROBE_LIVE_ONLY']='1'
    with (run_dir/'stdout.log').open('w') as log:
        proc = subprocess.Popen([str(exe)],env=env,stdout=log,stderr=subprocess.STDOUT)
        try:
            root = wait_for(lambda:window_of(proc),'app window')
            user.ShowWindow(root,9)
            width = min(1280,user.GetSystemMetrics(0)-24)
            height = min(720,user.GetSystemMetrics(1)-70)
            user.SetWindowPos(root,wt.HWND(-1),8,24,width,height,0)
            user.SetForegroundWindow(root)
            for attempt in range(35):
                time.sleep(1)
                screenshot = capture(root)
                interior = screenshot.crop((40,90,screenshot.width-40,screenshot.height-40))
                visible = [v for v in views(root) if v['visible'] and v['region']!=1]
                if max(ImageStat.Stat(interior).stddev)>5 and (native or visible):
                    break
                if attempt in (0, 5, 15, 30):
                    screenshot.save(run_dir/f'waiting-{attempt}.png')
                    print(label, 'waiting',attempt,'views',views(root),flush=True)
                    user.SetWindowPos(root,wt.HWND(-1),8,24,width-1 if attempt%2 else width,height,0)
                    user.SetForegroundWindow(root)
            assert pid(user.GetForegroundWindow()) == proc.pid, 'Native app is not foreground'
            initial = capture(root)
            initial.save(run_dir/'initial.png')
            print(label, 'window',rectangle(root),'views',views(root),'pixel variation',ImageStat.Stat(initial).stddev,flush=True)
            if max(ImageStat.Stat(initial.crop((40,90,initial.width-40,initial.height-40))).stddev)<5:
                raise RuntimeError('Native window capture was blank')
            x,y,r,b = rectangle(root)
            point = (r-100, y+height//2)
            if not native:
                visible = [v for v in views(root) if v['visible'] and v['region']!=1]
                if not visible:
                    raise RuntimeError('No actual HTML WebView2 child window')
                v = max(visible,key=lambda v:v['rect'][2]-v['rect'][0])
                point = (max(x+width//2,min(r-35,(v['rect'][0]+v['rect'][2])//2)), y+height//2)
                try:
                    with urllib.request.urlopen('http://127.0.0.1:9228/json/list',timeout=3) as response:
                        (run_dir/'cdp-targets.json').write_bytes(response.read())
                except Exception as error:
                    print('CDP unavailable:',error,flush=True)
            sequence(root,run_dir/'slow',*point,[(1.0,-120),(1.75,-120),(2.5,-120),(3.25,120),(4.0,120),(4.75,120)],6)
            sequence(root,run_dir/'fast',*point,[(1+i*.04,-120) for i in range(14)]+[(2.6+i*.04,120) for i in range(14)],4.2)
        finally:
            subprocess.run(['taskkill','/PID',str(proc.pid),'/T','/F'],capture_output=True)
            proc.wait(timeout=10)
            for logfile in profile.rglob('nimbra.log'):
                shutil.copyfile(logfile,run_dir/'nimbra.log')
            shutil.rmtree(profile,ignore_errors=True)

print('Windows',sys.getwindowsversion(),'screen',(user.GetSystemMetrics(0),user.GetSystemMetrics(1)),flush=True)
errors = []
for label,native,images,live in [
        ('html-images',False,True,False),
        ('html-images-live-only',False,True,True),
        ('html-no-images',False,False,False),
        ('native-images',True,True,False)]:
    try:
        run(label,native,images,live)
    except Exception as error:
        print(label,repr(error),flush=True)
        errors.append(str(error))
if errors:
    raise RuntimeError(errors)
