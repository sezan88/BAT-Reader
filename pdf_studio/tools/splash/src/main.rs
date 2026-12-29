#![windows_subsystem = "windows"]

use std::env;
use std::f32::consts::TAU;
use std::fs::File;
use std::io::{self, BufRead, BufReader};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Receiver, Sender};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use rodio::{Decoder, OutputStream, Sink};
use tiny_skia::{
    Color, FillRule, FilterQuality, Paint, PathBuilder, Pixmap, PixmapPaint, Rect, Transform,
};
use windows::core::PCWSTR;
use windows::Win32::Foundation::{COLORREF, HINSTANCE, HWND, LPARAM, LRESULT, POINT, RECT, SIZE, WPARAM};
use windows::Win32::Graphics::Gdi::{
    CreateCompatibleDC, CreateDIBSection, CreateFontW, DeleteDC, DeleteObject, DrawTextW, GetDC,
    ReleaseDC, SelectObject, SetBkMode, SetTextColor, BITMAPINFO, BITMAPINFOHEADER, BI_RGB,
    BLENDFUNCTION, CLEARTYPE_QUALITY, DIB_RGB_COLORS, DT_CENTER, DT_NOCLIP, DT_RIGHT,
    DT_SINGLELINE, DT_TOP, DT_VCENTER, FW_BOLD, FW_NORMAL, TRANSPARENT,
};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::HiDpi::{
    GetDpiForSystem, SetProcessDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
};
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DestroyWindow, DispatchMessageW, GetSystemMetrics,
    PeekMessageW, RegisterClassExW, SetWindowPos, ShowWindow, TranslateMessage,
    UpdateLayeredWindow, CS_HREDRAW, CS_VREDRAW, HWND_TOPMOST, MSG, PM_REMOVE, SM_CXSCREEN,
    SM_CYSCREEN, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, SWP_SHOWWINDOW, SW_SHOWNOACTIVATE,
    ULW_ALPHA, WM_DESTROY, WNDCLASSEXW, WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST, WS_POPUP,
};

const APP_DISPLAY_NAME: &str = "B  A  T  R  E  A  D  E  R";
const LOADING_SECONDS: f32 = 5.5;
const FALLBACK_SECONDS: f32 = 5.0;
const SPLASH_SPEED: f32 = 1.6;
const AUDIO_START_TIMEOUT: f32 = 4.0;
const HOLD_TIMEOUT: f32 = 10.0;
const SCROLL_SPEED: f32 = 0.25;
const SOUND_VOLUME: f32 = 0.8;
const FADE_OUT_S: f32 = 0.30;

const AC_SRC_OVER: u8 = 0;
const AC_SRC_ALPHA: u8 = 1;

const GRADIENT_STOPS: [(u8, u8, u8); 5] = [
    (0x00, 0xE5, 0xFF),
    (0x29, 0x79, 0xFF),
    (0x7C, 0x4D, 0xFF),
    (0x00, 0xF0, 0xC8),
    (0x00, 0xE5, 0xFF),
];

enum Msg {
    AudioOk { t_play: Instant, length_s: f32 },
    AudioUnavail,
    Ready,
    Status(String),
    Abort,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum State {
    WaitingAudio,
    Running,
    Hold,
    Finishing,
}

struct SplashClock {
    t0: Instant,
    t_wait_start: Instant,
    t_play_start: Option<Instant>,
    state: State,
    duration: f32,
    fallback_seconds: f32,
    ready: bool,
    hold_start: Option<Instant>,
    progress: f32,
}

impl SplashClock {
    fn new(fallback_seconds: f32) -> Self {
        let now = Instant::now();
        Self {
            t0: now,
            t_wait_start: now,
            t_play_start: None,
            state: State::WaitingAudio,
            duration: fallback_seconds / SPLASH_SPEED,
            fallback_seconds,
            ready: false,
            hold_start: None,
            progress: 0.0,
        }
    }

    fn on_audio_started(&mut self, t_play: Instant, length_s: f32) {
        if self.state != State::WaitingAudio {
            return;
        }
        let d = if length_s > 0.1 {
            length_s.min(15.0)
        } else {
            self.fallback_seconds
        };
        self.t_play_start = Some(t_play);
        self.duration = d / SPLASH_SPEED;
        self.state = State::Running;
    }

    fn on_audio_unavailable(&mut self) {
        if self.state != State::WaitingAudio {
            return;
        }
        self.t_play_start = Some(Instant::now());
        self.duration = self.fallback_seconds / SPLASH_SPEED;
        self.state = State::Running;
    }

    fn set_ready(&mut self) {
        self.ready = true;
    }

    fn step(&mut self, now: Instant) -> f32 {
        if self.state == State::WaitingAudio {
            if now.duration_since(self.t_wait_start).as_secs_f32() >= AUDIO_START_TIMEOUT {
                self.on_audio_unavailable();
            } else {
                self.progress = 0.0;
                return 0.0;
            }
        }

        if self.state == State::Running {
            let t_play = self.t_play_start.unwrap_or(now);
            let raw = now.duration_since(t_play).as_secs_f32() / self.duration.max(1e-5);
            let clamped = if raw >= 1.0 - 1e-6 { 1.0 } else { raw.clamp(0.0, 1.0) };
            self.progress = self.progress.max(clamped);
            if self.progress >= 1.0 {
                self.progress = 1.0;
                if self.ready {
                    self.state = State::Finishing;
                } else {
                    self.state = State::Hold;
                    self.hold_start = Some(now);
                }
            }
            return self.progress;
        }

        if self.state == State::Hold {
            self.progress = 1.0;
            let timed_out = self
                .hold_start
                .map(|hs| now.duration_since(hs).as_secs_f32() >= HOLD_TIMEOUT)
                .unwrap_or(false);
            if self.ready || timed_out {
                self.state = State::Finishing;
            }
            return 1.0;
        }

        1.0
    }
}

struct Args {
    logo: Option<PathBuf>,
    sound: Option<PathBuf>,
}

fn parse_args() -> Args {
    let mut logo = None;
    let mut sound = None;
    let argv: Vec<String> = env::args().collect();
    let mut i = 1;
    while i < argv.len() {
        match argv[i].as_str() {
            "--logo" if i + 1 < argv.len() => {
                logo = Some(PathBuf::from(&argv[i + 1]));
                i += 2;
            }
            "--sound" if i + 1 < argv.len() => {
                sound = Some(PathBuf::from(&argv[i + 1]));
                i += 2;
            }
            _ => i += 1,
        }
    }
    if logo.is_none() || sound.is_none() {
        if let Ok(exe) = env::current_exe() {
            if let Some(assets_dir) = exe.parent().and_then(|p| p.parent()) {
                if logo.is_none() {
                    let p = assets_dir.join("icons").join("logo.png");
                    if p.is_file() {
                        logo = Some(p);
                    }
                }
                if sound.is_none() {
                    let p = assets_dir.join("sounds").join("loading.mp3");
                    if p.is_file() {
                        sound = Some(p);
                    }
                }
            }
        }
    }
    Args { logo, sound }
}

fn srgb_to_linear(c: f32) -> f32 {
    if c <= 0.04045 {
        c / 12.92
    } else {
        ((c + 0.055) / 1.055).powf(2.4)
    }
}

fn linear_to_srgb(c: f32) -> f32 {
    let c = c.clamp(0.0, 1.0);
    if c <= 0.003_130_8 {
        12.92 * c
    } else {
        1.055 * c.powf(1.0 / 2.4) - 0.055
    }
}

fn rgb_to_oklab(r: u8, g: u8, b: u8) -> (f32, f32, f32) {
    let lr = srgb_to_linear(r as f32 / 255.0);
    let lg = srgb_to_linear(g as f32 / 255.0);
    let lb = srgb_to_linear(b as f32 / 255.0);
    let l = 0.412_221_46 * lr + 0.536_332_55 * lg + 0.051_445_995 * lb;
    let m = 0.211_903_5 * lr + 0.680_699_5 * lg + 0.107_396_96 * lb;
    let s = 0.088_302_46 * lr + 0.281_718_84 * lg + 0.629_978_7 * lb;
    let l_ = l.cbrt();
    let m_ = m.cbrt();
    let s_ = s.cbrt();
    (
        0.210_454_26 * l_ + 0.793_617_8 * m_ - 0.004_072_047 * s_,
        1.977_998_5 * l_ - 2.428_592_2 * m_ + 0.450_593_7 * s_,
        0.025_904_037 * l_ + 0.782_771_77 * m_ - 0.808_675_77 * s_,
    )
}

fn oklab_to_rgb(l: f32, a: f32, b: f32) -> (u8, u8, u8) {
    let l_ = l + 0.396_337_78 * a + 0.215_803_76 * b;
    let m_ = l - 0.105_561_346 * a - 0.063_854_17 * b;
    let s_ = l - 0.089_484_18 * a - 1.291_485_5 * b;
    let l3 = l_ * l_ * l_;
    let m3 = m_ * m_ * m_;
    let s3 = s_ * s_ * s_;
    let lr = 4.076_741_7 * l3 - 3.307_711_6 * m3 + 0.230_969_94 * s3;
    let lg = -1.268_438 * l3 + 2.609_757_4 * m3 - 0.341_319_4 * s3;
    let lb = -0.004_196_086_3 * l3 - 0.703_418_6 * m3 + 1.707_614_7 * s3;
    (
        (linear_to_srgb(lr) * 255.0).round() as u8,
        (linear_to_srgb(lg) * 255.0).round() as u8,
        (linear_to_srgb(lb) * 255.0).round() as u8,
    )
}

fn build_gradient_row(bw: usize) -> Vec<(u8, u8, u8)> {
    let stops: Vec<(f32, f32, f32)> = GRADIENT_STOPS
        .iter()
        .map(|&(r, g, b)| rgb_to_oklab(r, g, b))
        .collect();
    let n_seg = stops.len() - 1;
    let mut row = Vec::with_capacity(bw * 2);
    for x in 0..bw {
        let u = (x as f32 / (bw.saturating_sub(1).max(1) as f32)) * n_seg as f32;
        let idx = (u as usize).min(n_seg - 1);
        let t = u - idx as f32;
        let (l0, a0, b0) = stops[idx];
        let (l1, a1, b1) = stops[idx + 1];
        row.push(oklab_to_rgb(l0 + (l1 - l0) * t, a0 + (a1 - a0) * t, b0 + (b1 - b0) * t));
    }
    let copy = row.clone();
    row.extend(copy);
    row
}

fn rounded_rect_path(x: f32, y: f32, w: f32, h: f32, r: f32) -> Option<tiny_skia::Path> {
    let r = r.min(w * 0.5).min(h * 0.5);
    let k = 0.552_284_8 * r;
    let mut pb = PathBuilder::new();
    pb.move_to(x + r, y);
    pb.line_to(x + w - r, y);
    pb.cubic_to(x + w - r + k, y, x + w, y + r - k, x + w, y + r);
    pb.line_to(x + w, y + h - r);
    pb.cubic_to(x + w, y + h - r + k, x + w - r + k, y + h, x + w - r, y + h);
    pb.line_to(x + r, y + h);
    pb.cubic_to(x + r - k, y + h, x, y + h - r + k, x, y + h - r);
    pb.line_to(x, y + r);
    pb.cubic_to(x, y + r - k, x + r - k, y, x + r, y);
    pb.close();
    pb.finish()
}

fn spawn_stdin_worker(tx: Sender<Msg>) {
    thread::Builder::new()
        .name("BATREADER-SplashStdin".to_string())
        .spawn(move || {
            let stdin = io::stdin();
            let reader = BufReader::new(stdin.lock());
            for line in reader.lines() {
                match line {
                    Ok(raw) => {
                        let s = raw.trim();
                        if s == "READY" {
                            let _ = tx.send(Msg::Ready);
                        } else if s == "ABORT" {
                            let _ = tx.send(Msg::Abort);
                            return;
                        } else if let Some(rest) = s.strip_prefix("STATUS ") {
                            let _ = tx.send(Msg::Status(rest.trim().to_string()));
                        }
                    }
                    Err(_) => break,
                }
            }
            let _ = tx.send(Msg::Abort);
        })
        .ok();
}

fn spawn_audio_worker(
    sound_path: Option<PathBuf>,
    fallback_mode: bool,
    tx: Sender<Msg>,
    stop_flag: Arc<AtomicBool>,
    fade_flag: Arc<AtomicBool>,
) {
    thread::Builder::new()
        .name("BATREADER-SplashAudio".to_string())
        .spawn(move || {
            if fallback_mode {
                let _ = tx.send(Msg::AudioUnavail);
                return;
            }
            let Some(path) = sound_path else {
                let _ = tx.send(Msg::AudioUnavail);
                return;
            };
            let file = match File::open(&path) {
                Ok(f) => f,
                Err(_) => {
                    let _ = tx.send(Msg::AudioUnavail);
                    return;
                }
            };
            let (_stream, handle) = match OutputStream::try_default() {
                Ok(s) => s,
                Err(_) => {
                    let _ = tx.send(Msg::AudioUnavail);
                    return;
                }
            };
            let sink = match Sink::try_new(&handle) {
                Ok(s) => s,
                Err(_) => {
                    let _ = tx.send(Msg::AudioUnavail);
                    return;
                }
            };
            let src = match Decoder::new(BufReader::new(file)) {
                Ok(s) => s,
                Err(_) => {
                    let _ = tx.send(Msg::AudioUnavail);
                    return;
                }
            };

            if stop_flag.load(Ordering::Relaxed) {
                return;
            }
            sink.set_volume(SOUND_VOLUME);
            sink.append(src);
            let t_play = Instant::now();
            if tx
                .send(Msg::AudioOk {
                    t_play,
                    length_s: LOADING_SECONDS,
                })
                .is_err()
            {
                sink.stop();
                return;
            }

            let mut fade_start: Option<Instant> = None;
            while !stop_flag.load(Ordering::Relaxed) && !sink.empty() {
                if fade_flag.load(Ordering::Relaxed) {
                    let fs = *fade_start.get_or_insert_with(Instant::now);
                    let f = (fs.elapsed().as_secs_f32() / 0.40).clamp(0.0, 1.0);
                    sink.set_volume(SOUND_VOLUME * (1.0 - f));
                    if f >= 1.0 {
                        sink.stop();
                        break;
                    }
                }
                thread::sleep(Duration::from_millis(16));
            }
        })
        .ok();
}

unsafe extern "system" fn wnd_proc(
    hwnd: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    if msg == WM_DESTROY {
        return LRESULT(0);
    }
    DefWindowProcW(hwnd, msg, wparam, lparam)
}

fn draw_text_gdi(
    hdc: windows::Win32::Graphics::Gdi::HDC,
    text: &str,
    font: windows::Win32::Graphics::Gdi::HFONT,
    color: u32,
    rect: &mut RECT,
    flags: u32,
) {
    let wide: Vec<u16> = text.encode_utf16().collect();
    unsafe {
        let old = SelectObject(hdc, font);
        SetBkMode(hdc, TRANSPARENT);
        SetTextColor(hdc, COLORREF(color));
        let mut wide_mut = wide;
        let _ = DrawTextW(
            hdc,
            &mut wide_mut,
            rect,
            windows::Win32::Graphics::Gdi::DRAW_TEXT_FORMAT(flags),
        );
        SelectObject(hdc, old);
    }
}

fn main() {
    let args = parse_args();
    let fallback_env = env::var("BATREADER_SPLASH_FALLBACK").ok();
    let fallback_s = fallback_env
        .as_deref()
        .and_then(|s| s.parse::<f32>().ok())
        .unwrap_or(FALLBACK_SECONDS);

    let (tx, rx): (Sender<Msg>, Receiver<Msg>) = mpsc::channel();
    let audio_stop = Arc::new(AtomicBool::new(false));
    let audio_fade = Arc::new(AtomicBool::new(false));

    // Start audio worker immediately before window creation.
    spawn_audio_worker(
        args.sound,
        fallback_env.is_some(),
        tx.clone(),
        audio_stop.clone(),
        audio_fade.clone(),
    );
    spawn_stdin_worker(tx);

    unsafe {
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    }

    let scale = unsafe { (GetDpiForSystem() as f32 / 96.0).max(1.0) };
    let w = (720.0 * scale).round() as i32;
    let h = (500.0 * scale).round() as i32;
    let sw = unsafe { GetSystemMetrics(SM_CXSCREEN) };
    let sh = unsafe { GetSystemMetrics(SM_CYSCREEN) };
    let win_x = ((sw - w) / 2).max(0);
    let win_y = ((sh - h) / 2).max(0);

    let class_name: Vec<u16> = "BATREADER_Splash_Native\0".encode_utf16().collect();
    let hinstance: HINSTANCE = unsafe { GetModuleHandleW(None).unwrap_or_default().into() };
    let wc = WNDCLASSEXW {
        cbSize: std::mem::size_of::<WNDCLASSEXW>() as u32,
        style: CS_HREDRAW | CS_VREDRAW,
        lpfnWndProc: Some(wnd_proc),
        hInstance: hinstance,
        lpszClassName: PCWSTR(class_name.as_ptr()),
        ..Default::default()
    };
    unsafe {
        RegisterClassExW(&wc);
    }

    let ex_style = WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST;
    let hwnd = match unsafe {
        CreateWindowExW(
            ex_style,
            PCWSTR(class_name.as_ptr()),
            PCWSTR(class_name.as_ptr()),
            WS_POPUP,
            win_x,
            win_y,
            w,
            h,
            None,
            None,
            hinstance,
            None,
        )
    } {
        Ok(hwnd) if !hwnd.is_invalid() => hwnd,
        _ => return,
    };

    unsafe {
        let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);
        let _ = SetWindowPos(
            hwnd,
            HWND_TOPMOST,
            win_x,
            win_y,
            w,
            h,
            SWP_NOACTIVATE | SWP_SHOWWINDOW | SWP_NOMOVE | SWP_NOSIZE,
        );
    }

    let screen_dc = unsafe { GetDC(None) };
    let mem_dc = unsafe { CreateCompatibleDC(screen_dc) };
    let bmi = BITMAPINFO {
        bmiHeader: BITMAPINFOHEADER {
            biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
            biWidth: w,
            biHeight: -h,
            biPlanes: 1,
            biBitCount: 32,
            biCompression: BI_RGB.0,
            ..Default::default()
        },
        ..Default::default()
    };
    let mut bits_ptr: *mut core::ffi::c_void = std::ptr::null_mut();
    let dib = match unsafe { CreateDIBSection(mem_dc, &bmi, DIB_RGB_COLORS, &mut bits_ptr, None, 0) }
    {
        Ok(d) if !d.is_invalid() && !bits_ptr.is_null() => d,
        _ => return,
    };
    let old_obj = unsafe { SelectObject(mem_dc, dib) };

    let font_face: Vec<u16> = "Segoe UI\0".encode_utf16().collect();
    let title_font = unsafe {
        CreateFontW(
            -(22.0 * scale * 96.0 / 72.0).round() as i32,
            0,
            0,
            0,
            FW_BOLD.0 as i32,
            0,
            0,
            0,
            0,
            0,
            0,
            CLEARTYPE_QUALITY.0 as u32,
            0,
            PCWSTR(font_face.as_ptr()),
        )
    };
    let pct_font = unsafe {
        CreateFontW(
            -(10.0 * scale * 96.0 / 72.0).round() as i32,
            0,
            0,
            0,
            FW_BOLD.0 as i32,
            0,
            0,
            0,
            0,
            0,
            0,
            CLEARTYPE_QUALITY.0 as u32,
            0,
            PCWSTR(font_face.as_ptr()),
        )
    };
    let status_font = unsafe {
        CreateFontW(
            -(10.0 * scale * 96.0 / 72.0).round() as i32,
            0,
            0,
            0,
            FW_NORMAL.0 as i32,
            0,
            0,
            0,
            0,
            0,
            0,
            CLEARTYPE_QUALITY.0 as u32,
            0,
            PCWSTR(font_face.as_ptr()),
        )
    };

    // Build static background pixmap (#0d0e1c -> #1a1a2e with 1px #263354 border)
    let mut bg = Pixmap::new(w as u32, h as u32).unwrap();
    for y in 0..h as usize {
        let f = y as f32 / (h.max(2) - 1) as f32;
        let r = (13.0 + 13.0 * f).round() as u8;
        let g = (14.0 + 12.0 * f).round() as u8;
        let b = (28.0 + 18.0 * f).round() as u8;
        let data = bg.data_mut();
        let row_start = y * w as usize * 4;
        for x in 0..w as usize {
            let i = row_start + x * 4;
            let border = y == 0 || y == (h as usize - 1) || x == 0 || x == (w as usize - 1);
            if border {
                data[i] = 0x26;
                data[i + 1] = 0x33;
                data[i + 2] = 0x54;
                data[i + 3] = 255;
            } else {
                data[i] = r;
                data[i + 1] = g;
                data[i + 2] = b;
                data[i + 3] = 255;
            }
        }
    }

    // Load logo.png if present
    let logo_pm = args.logo.and_then(|p| Pixmap::load_png(p).ok());
    let logo_cy = (h as f32 * 0.36).round();
    let logo_box = 300.0 * scale;

    let bw = (420.0 * scale).round() as i32;
    let bh = (8.0 * scale).round().max(4.0) as i32;
    let bx = (w - bw) / 2;
    let by = (h as f32 * 0.78).round() as i32;
    let grad_row = build_gradient_row(bw as usize);

    let mut frame = bg.clone();
    let mut clock = SplashClock::new(fallback_s);
    let mut status_text = "Starting...".to_string();
    let mut fade_start: Option<Instant> = None;
    let mut first_frame_done = false;
    let mut msg = MSG::default();

    let dst_pt = POINT { x: win_x, y: win_y };
    let size = SIZE { cx: w, cy: h };
    let src_pt = POINT { x: 0, y: 0 };

    'main_loop: loop {
        let f0 = Instant::now();

        while let Ok(ev) = rx.try_recv() {
            match ev {
                Msg::AudioOk { t_play, length_s } => {
                    if clock.state != State::WaitingAudio {
                        audio_stop.store(true, Ordering::Relaxed);
                    } else {
                        clock.on_audio_started(t_play, length_s);
                    }
                }
                Msg::AudioUnavail => clock.on_audio_unavailable(),
                Msg::Ready => clock.set_ready(),
                Msg::Status(s) if !s.is_empty() => status_text = s,
                Msg::Status(_) => {}
                Msg::Abort => {
                    audio_stop.store(true, Ordering::Relaxed);
                    break 'main_loop;
                }
            }
        }

        unsafe {
            while PeekMessageW(&mut msg, hwnd, 0, 0, PM_REMOVE).as_bool() {
                let _ = TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
        }

        let p = clock.step(f0);
        if clock.state == State::Hold && status_text != "Almost ready..." {
            status_text = "Almost ready...".to_string();
        }
        if clock.state == State::Finishing && fade_start.is_none() {
            audio_fade.store(true, Ordering::Relaxed);
            fade_start = Some(f0);
        }

        let win_alpha = if let Some(fs) = fade_start {
            let e = fs.elapsed().as_secs_f32();
            if e < 0.05 {
                1.0
            } else {
                let t = ((e - 0.05) / FADE_OUT_S).clamp(0.0, 1.0);
                if t >= 1.0 {
                    break;
                }
                1.0 - t
            }
        } else {
            1.0
        };

        // Compose frame
        frame.data_mut().copy_from_slice(bg.data());

        // Breathing cyan glow behind logo
        let glow_t = (f0.duration_since(clock.t0).as_secs_f32() * TAU * 0.8).sin() * 0.5 + 0.5;
        let glow_alpha = 0.22 + (0.48 - 0.22) * glow_t;
        let glow_r = 140.0 * scale;
        for step in (1..=5).rev() {
            let r = glow_r * (step as f32 / 5.0);
            let a = (glow_alpha * 0.20 * (6 - step) as f32 / 5.0 * 255.0) as u8;
            let mut pb = PathBuilder::new();
            pb.push_circle(w as f32 * 0.5, logo_cy, r);
            if let Some(path) = pb.finish() {
                let mut paint = Paint::default();
                paint.anti_alias = true;
                paint.set_color(Color::from_rgba8(0x00, 0xE5, 0xFF, a));
                frame.fill_path(&path, &paint, FillRule::Winding, Transform::identity(), None);
            }
        }

        if let Some(ref lpm) = logo_pm {
            let s = (logo_box / lpm.width() as f32)
                .min(logo_box / lpm.height() as f32)
                .min(1.0);
            let dw = lpm.width() as f32 * s;
            let dh = lpm.height() as f32 * s;
            let tx = (w as f32 - dw) * 0.5;
            let ty = logo_cy - dh * 0.5;
            let mut paint = PixmapPaint::default();
            paint.quality = FilterQuality::Bilinear;
            frame.draw_pixmap(
                0,
                0,
                lpm.as_ref(),
                &paint,
                Transform::from_scale(s, s).post_translate(tx, ty),
                None,
            );
        }

        // Progress track
        if let Some(track) = rounded_rect_path(bx as f32, by as f32, bw as f32, bh as f32, bh as f32 * 0.5) {
            let mut paint = Paint::default();
            paint.anti_alias = true;
            paint.set_color(Color::from_rgba8(0x26, 0x33, 0x54, 255));
            frame.fill_path(&track, &paint, FillRule::Winding, Transform::identity(), None);
        }

        // Scrolling OKLab gradient fill
        let fill_w = if p > 0.0 {
            ((p * bw as f32).round() as i32).max(bh).min(bw)
        } else {
            0
        };
        if fill_w > 0 {
            let mut bar_pm = Pixmap::new(bw as u32, bh as u32).unwrap();
            let x_off = ((f0.duration_since(clock.t0).as_secs_f32() * SCROLL_SPEED).fract() * bw as f32).round() as usize;
            let bdata = bar_pm.data_mut();
            let rad = bh as f32 * 0.5;
            for py in 0..bh as usize {
                for px in 0..fill_w as usize {
                    // Rounded pill corner mask
                    let dx = if (px as f32) < rad {
                        rad - px as f32 - 0.5
                    } else if px as f32 > (fill_w as f32 - rad) {
                        px as f32 + 0.5 - (fill_w as f32 - rad)
                    } else {
                        0.0
                    };
                    let dy = (py as f32 + 0.5 - rad).abs();
                    if dx > 0.0 && (dx * dx + dy * dy) > (rad * rad) {
                        continue;
                    }
                    let (r, g, b) = grad_row[(x_off + px) % grad_row.len()];
                    let idx = (py * bw as usize + px) * 4;
                    bdata[idx] = r;
                    bdata[idx + 1] = g;
                    bdata[idx + 2] = b;
                    bdata[idx + 3] = 255;
                }
            }
            if let Some(_r) = Rect::from_xywh(0.0, 0.0, bw as f32, bh as f32) {
                frame.draw_pixmap(
                    bx,
                    by,
                    bar_pm.as_ref(),
                    &PixmapPaint::default(),
                    Transform::identity(),
                    None,
                );
            }
        }

        // Convert RGBA -> premultiplied BGRA into DIB
        let src = frame.data();
        let dst = unsafe { std::slice::from_raw_parts_mut(bits_ptr as *mut u8, src.len()) };
        for (sp, dp) in src.chunks_exact(4).zip(dst.chunks_exact_mut(4)) {
            dp[0] = sp[2];
            dp[1] = sp[1];
            dp[2] = sp[0];
            dp[3] = sp[3];
        }

        // Draw crisp GDI text directly onto the DIB (COLORREF is 0x00BBGGRR)
        let mut title_rc = RECT {
            left: 0,
            top: (h as f32 * 0.64).round() as i32,
            right: w,
            bottom: (h as f32 * 0.72).round() as i32,
        };
        draw_text_gdi(
            mem_dc,
            APP_DISPLAY_NAME,
            title_font,
            0x00EA_EAEA,
            &mut title_rc,
            DT_CENTER.0 | DT_VCENTER.0 | DT_SINGLELINE.0 | DT_NOCLIP.0,
        );

        let pct_str = format!("{}%", (p * 100.0).round() as i32);
        let mut pct_rc = RECT {
            left: bx,
            top: by - (34.0 * scale).round() as i32,
            right: bx + bw,
            bottom: by - (10.0 * scale).round() as i32,
        };
        draw_text_gdi(
            mem_dc,
            &pct_str,
            pct_font,
            0x00FF_E79B, // #9BE7FF in BGR
            &mut pct_rc,
            DT_RIGHT.0 | DT_VCENTER.0 | DT_SINGLELINE.0 | DT_NOCLIP.0,
        );

        let mut status_rc = RECT {
            left: 0,
            top: by + bh + (16.0 * scale).round() as i32,
            right: w,
            bottom: by + bh + (44.0 * scale).round() as i32,
        };
        draw_text_gdi(
            mem_dc,
            &status_text,
            status_font,
            0x00B0_A0A0, // #a0a0b0 in BGR
            &mut status_rc,
            DT_CENTER.0 | DT_TOP.0 | DT_SINGLELINE.0 | DT_NOCLIP.0,
        );

        // Ensure text pixels have alpha = 255 for UpdateLayeredWindow
        for dp in dst.chunks_exact_mut(4) {
            dp[3] = 255;
        }

        let blend = BLENDFUNCTION {
            BlendOp: AC_SRC_OVER,
            BlendFlags: 0,
            SourceConstantAlpha: (win_alpha * 255.0).round() as u8,
            AlphaFormat: AC_SRC_ALPHA,
        };
        unsafe {
            let _ = UpdateLayeredWindow(
                hwnd,
                screen_dc,
                Some(&dst_pt),
                Some(&size),
                mem_dc,
                Some(&src_pt),
                COLORREF(0),
                Some(&blend),
                ULW_ALPHA,
            );
        }

        if !first_frame_done {
            first_frame_done = true;
            clock.t_wait_start = Instant::now();
        }

        let spent = f0.elapsed();
        let target = Duration::from_millis(16);
        if spent < target {
            thread::sleep(target - spent);
        }
    }

    audio_stop.store(true, Ordering::Relaxed);
    unsafe {
        let _ = DeleteObject(title_font);
        let _ = DeleteObject(pct_font);
        let _ = DeleteObject(status_font);
        SelectObject(mem_dc, old_obj);
        let _ = DeleteObject(dib);
        let _ = DeleteDC(mem_dc);
        ReleaseDC(None, screen_dc);
        let _ = DestroyWindow(hwnd);
    }
}
