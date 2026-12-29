#![windows_subsystem = "windows"]

use std::env;
use std::f32::consts::{PI, TAU};
use std::fs::{self, File, OpenOptions};
use std::io::{BufReader, Write};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use rodio::{Decoder, OutputStream, Sink};
use tiny_skia::{Color, FillRule, Paint, PathBuilder, Pixmap, Stroke, Transform};
use windows::core::PCWSTR;
use windows::Win32::Foundation::{COLORREF, HINSTANCE, HWND, LPARAM, LRESULT, POINT, SIZE, WPARAM};
use windows::Win32::Graphics::Gdi::{
    CreateCompatibleDC, CreateDIBSection, DeleteDC, DeleteObject, GetDC, ReleaseDC, SelectObject,
    BITMAPINFO, BITMAPINFOHEADER, BI_RGB, BLENDFUNCTION, DIB_RGB_COLORS,
};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::HiDpi::{
    SetProcessDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
};
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DestroyWindow, DispatchMessageW, PeekMessageW,
    RegisterClassExW, SetWindowPos, ShowWindow, TranslateMessage, UpdateLayeredWindow,
    CS_HREDRAW, CS_VREDRAW, HWND_TOPMOST, MSG, PM_REMOVE, SWP_NOACTIVATE,
    SWP_NOMOVE, SWP_NOSIZE, SWP_SHOWWINDOW, SW_SHOWNOACTIVATE, ULW_ALPHA, WM_DESTROY,
    WNDCLASSEXW, WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST,
    WS_EX_TRANSPARENT, WS_POPUP,
};

/// Total animation duration in seconds (elapsed-time driven).
const DURATION_S: f32 = 1.05;
/// Hard watchdog timeout in seconds.
const WATCHDOG_S: f32 = 3.0;
/// Swarm burst origin as fractions of window width and height.
const VP_X_FRAC: f32 = 0.50;
const VP_Y_FRAC: f32 = 0.64;
/// Bat count bounds, scaled by window area.
const MIN_BATS: usize = 60;
const MAX_BATS: usize = 120;

/// Body color (almost black).
const BAT_R: u8 = 7;
const BAT_G: u8 = 7;
const BAT_B: u8 = 12;
/// Thin blue rim light.
const RIM_R: u8 = 42;
const RIM_G: u8 = 74;
const RIM_B: u8 = 102;

const AC_SRC_OVER: u8 = 0;
const AC_SRC_ALPHA: u8 = 1;

struct Args {
    x: i32,
    y: i32,
    w: i32,
    h: i32,
    seed: u64,
    sound: Option<String>,
}

fn log_error(msg: &str) {
    let home = env::var("USERPROFILE")
        .or_else(|_| env::var("HOME"))
        .unwrap_or_else(|_| ".".to_string());
    let dir = PathBuf::from(home).join(".pdf_studio");
    let _ = fs::create_dir_all(&dir);
    let path = dir.join("bat_fx_native.log");
    if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(path) {
        let _ = writeln!(f, "{}", msg);
    }
}

fn parse_args() -> Args {
    let mut x = 100i32;
    let mut y = 100i32;
    let mut w = 1280i32;
    let mut h = 720i32;
    let mut seed = 42u64;
    let mut sound: Option<String> = None;

    let argv: Vec<String> = env::args().collect();
    let mut i = 1;
    while i < argv.len() {
        match argv[i].as_str() {
            "--x" if i + 1 < argv.len() => {
                x = argv[i + 1].parse().unwrap_or(x);
                i += 2;
            }
            "--y" if i + 1 < argv.len() => {
                y = argv[i + 1].parse().unwrap_or(y);
                i += 2;
            }
            "--w" if i + 1 < argv.len() => {
                w = argv[i + 1].parse().unwrap_or(w);
                i += 2;
            }
            "--h" if i + 1 < argv.len() => {
                h = argv[i + 1].parse().unwrap_or(h);
                i += 2;
            }
            "--seed" if i + 1 < argv.len() => {
                seed = argv[i + 1].parse().unwrap_or(seed);
                i += 2;
            }
            "--sound" if i + 1 < argv.len() => {
                sound = Some(argv[i + 1].clone());
                i += 2;
            }
            _ => {
                i += 1;
            }
        }
    }

    w = w.clamp(200, 8000);
    h = h.clamp(200, 8000);
    Args {
        x,
        y,
        w,
        h,
        seed,
        sound,
    }
}

/// Deterministic xorshift64* RNG.
struct Rng(u64);

impl Rng {
    fn new(seed: u64) -> Self {
        Self(if seed == 0 { 0x9E3779B97F4A7C15 } else { seed })
    }
    fn next_u64(&mut self) -> u64 {
        let mut x = self.0;
        x ^= x >> 12;
        x ^= x << 25;
        x ^= x >> 27;
        self.0 = x;
        x.wrapping_mul(0x2545F4914F6CDD1D)
    }
    fn next_f32(&mut self) -> f32 {
        ((self.next_u64() >> 40) as f32) / ((1u64 << 24) as f32)
    }
    fn range(&mut self, lo: f32, hi: f32) -> f32 {
        lo + (hi - lo) * self.next_f32()
    }
}

#[derive(Clone, Copy)]
struct BatSpec {
    angle: f32,
    layer: u8, // 0 = far, 1 = mid, 2 = near
    delay: f32,
    life: f32,
    r_max: f32,
    flap_hz: f32,
    phase: f32,
    wobble_amp: f32,
    wobble_f: f32,
    wobble_ph: f32,
    base_span: f32,
    trails: u8,
}

fn make_bat_specs(w: f32, h: f32, seed: u64) -> Vec<BatSpec> {
    let mut rng = Rng::new(seed);
    let area = (w * h) as usize;
    let count = (area / 14_000).clamp(MIN_BATS, MAX_BATS);
    let r_max = (w * w + h * h).sqrt() * 0.80;

    let mut specs = Vec::with_capacity(count);
    for _ in 0..count {
        let lr = rng.next_f32();
        let layer = if lr < 0.36 {
            0
        } else if lr < 0.76 {
            1
        } else {
            2
        };
        let deg = rng.range(-172.0, -8.0);
        let angle = deg * PI / 180.0;
        let delay = rng.range(0.0, 0.20);
        let life = match layer {
            0 => rng.range(0.70, 0.90),
            1 => rng.range(0.58, 0.78),
            _ => rng.range(0.46, 0.68),
        };
        let layer_r = match layer {
            0 => r_max * rng.range(0.60, 0.80),
            1 => r_max * rng.range(0.82, 1.00),
            _ => r_max * rng.range(1.00, 1.22),
        };
        let flap_hz = rng.range(14.0, 22.0);
        let phase = rng.range(0.0, TAU);
        let wobble_amp = rng.range(8.0, 28.0) * (0.6 + 0.35 * layer as f32);
        let wobble_f = rng.range(4.0, 8.5);
        let wobble_ph = rng.range(0.0, TAU);
        let base_span = match layer {
            0 => rng.range(22.0, 36.0),
            1 => rng.range(38.0, 60.0),
            _ => rng.range(64.0, 102.0),
        };
        let trails = if layer == 2 {
            3
        } else if layer == 1 {
            2
        } else {
            1
        };

        specs.push(BatSpec {
            angle,
            layer,
            delay,
            life,
            r_max: layer_r,
            flap_hz,
            phase,
            wobble_amp,
            wobble_f,
            wobble_ph,
            base_span,
            trails,
        });
    }

    // Draw far bats first so near bats overlap properly.
    specs.sort_by_key(|s| s.layer);
    specs
}

fn bat_pos(sp: &BatSpec, vp_x: f32, vp_y: f32, t: f32) -> (f32, f32, f32, f32) {
    let u = ((t - sp.delay) / sp.life.max(1e-5)).clamp(0.0, 1.0);
    // Short ease-in at start, accelerating as it rushes toward the camera.
    let ease = u * u * (0.35 + 0.65 * u);
    let r = sp.r_max * (0.04 + 0.96 * ease);
    let wob = sp.wobble_amp * (TAU * sp.wobble_f * t + sp.wobble_ph).sin() * u;
    let nx = -sp.angle.sin();
    let ny = sp.angle.cos();
    let x = vp_x + r * sp.angle.cos() + wob * nx;
    let y = vp_y + r * sp.angle.sin() + wob * ny;
    (x, y, u, wob)
}

fn draw_bat_vector(
    pixmap: &mut Pixmap,
    x: f32,
    y: f32,
    span: f32,
    heading_rad: f32,
    bank_rad: f32,
    flap_phase: f32,
    alpha: f32,
    soft_rim: bool,
) {
    if alpha <= 0.01 || span <= 1.0 {
        return;
    }

    let flap = flap_phase.sin();
    let h = span * 0.62;
    let wing_y_tip = -flap * h * 0.42;
    let wing_y_mid = -flap * h * 0.28;
    let wing_span_x = span * (0.46 + 0.08 * flap.cos());
    let mid_x = wing_span_x * 0.52;

    let mut pb = PathBuilder::new();
    // Smooth bezier scalloped bat silhouette
    pb.move_to(0.0, -h * 0.14);
    // Right wing leading edge
    pb.cubic_to(
        mid_x * 0.5,
        wing_y_mid - h * 0.12,
        mid_x,
        wing_y_mid - h * 0.04,
        wing_span_x,
        wing_y_tip,
    );
    // Right wing trailing scallops
    pb.quad_to(wing_span_x * 0.78, h * 0.06, wing_span_x * 0.68, h * 0.18);
    pb.quad_to(wing_span_x * 0.52, h * 0.08, wing_span_x * 0.40, h * 0.22);
    pb.quad_to(wing_span_x * 0.24, h * 0.12, wing_span_x * 0.12, h * 0.26);
    // Tail notch
    pb.quad_to(0.0, h * 0.18, -wing_span_x * 0.12, h * 0.26);
    // Left wing trailing scallops
    pb.quad_to(-wing_span_x * 0.24, h * 0.12, -wing_span_x * 0.40, h * 0.22);
    pb.quad_to(-wing_span_x * 0.52, h * 0.08, -wing_span_x * 0.68, h * 0.18);
    pb.quad_to(-wing_span_x * 0.78, h * 0.06, -wing_span_x, wing_y_tip);
    // Left wing leading edge
    pb.cubic_to(
        -mid_x,
        wing_y_mid - h * 0.04,
        -mid_x * 0.5,
        wing_y_mid - h * 0.12,
        0.0,
        -h * 0.14,
    );
    pb.close();

    // Small pointed ears + head
    let head_r = span * 0.065;
    let hy = -h * 0.18;
    pb.move_to(-head_r * 0.85, hy);
    pb.line_to(-head_r * 0.45, hy - head_r * 1.55);
    pb.line_to(-head_r * 0.05, hy - head_r * 0.45);
    pb.line_to(head_r * 0.05, hy - head_r * 0.45);
    pb.line_to(head_r * 0.45, hy - head_r * 1.55);
    pb.line_to(head_r * 0.85, hy);
    pb.close();

    let Some(path) = pb.finish() else {
        return;
    };

    // Rotate so bat's nose faces direction of travel (+90 deg offset because nose is at -y)
    let rot_deg = (heading_rad + bank_rad) * 180.0 / PI + 90.0;
    let ts = Transform::from_rotate(rot_deg).post_translate(x, y);

    let a_u8 = (alpha.clamp(0.0, 1.0) * 255.0) as u8;
    let mut fill_paint = Paint::default();
    fill_paint.anti_alias = true;
    fill_paint.set_color(Color::from_rgba8(BAT_R, BAT_G, BAT_B, a_u8));
    pixmap.fill_path(&path, &fill_paint, FillRule::Winding, ts, None);

    if soft_rim {
        let rim_a = (alpha.clamp(0.0, 1.0) * 200.0) as u8;
        let mut rim_paint = Paint::default();
        rim_paint.anti_alias = true;
        rim_paint.set_color(Color::from_rgba8(RIM_R, RIM_G, RIM_B, rim_a));
        let mut stroke = Stroke::default();
        stroke.width = (span * 0.022).clamp(0.8, 2.2);
        pixmap.stroke_path(&path, &rim_paint, &stroke, ts, None);
    }
}

fn render_frame(pixmap: &mut Pixmap, specs: &[BatSpec], w: f32, h: f32, t: f32) {
    pixmap.fill(Color::from_rgba8(0, 0, 0, 0));
    let vp_x = w * VP_X_FRAC;
    let vp_y = h * VP_Y_FRAC;

    let global_fade = if t > DURATION_S - 0.24 {
        ((DURATION_S - t) / 0.24).clamp(0.0, 1.0)
    } else {
        1.0
    };

    for sp in specs {
        if t < sp.delay || t > sp.delay + sp.life {
            continue;
        }
        let (x, y, u, _wob) = bat_pos(sp, vp_x, vp_y, t);
        let dt_probe = 0.014;
        let (px, py, _, _) = bat_pos(sp, vp_x, vp_y, (t - dt_probe).max(sp.delay));
        let heading = (y - py).atan2(x - px);
        let wob_vel = (TAU * sp.wobble_f * t + sp.wobble_ph).cos();
        let bank = wob_vel * 0.26;

        let depth_scale = match sp.layer {
            0 => 0.65 + u * 0.85,
            1 => 0.72 + u * 1.15,
            _ => 0.80 + u * 1.65,
        };
        let span = sp.base_span * depth_scale;
        let fade_in = (u / 0.12).clamp(0.0, 1.0);
        let fade_out = ((1.0 - u) / 0.22).clamp(0.0, 1.0);
        let layer_alpha = match sp.layer {
            0 => 0.72,
            1 => 0.88,
            _ => 0.98,
        };
        let base_alpha = fade_in * fade_out * global_fade * layer_alpha;

        // Motion trail ghosts behind fast bats
        for g in (1..=sp.trails).rev() {
            let tg = (t - g as f32 * 0.022).max(sp.delay);
            let (gx, gy, gu, _) = bat_pos(sp, vp_x, vp_y, tg);
            let g_alpha = base_alpha * (0.28 / g as f32) * (0.3 + 0.7 * gu);
            let g_phase = TAU * sp.flap_hz * tg + sp.phase;
            let g_span = span * (0.96 - 0.04 * g as f32);
            draw_bat_vector(pixmap, gx, gy, g_span, heading, bank, g_phase, g_alpha, false);
        }

        let flap_phase = TAU * sp.flap_hz * t + sp.phase;
        draw_bat_vector(
            pixmap,
            x,
            y,
            span,
            heading,
            bank,
            flap_phase,
            base_alpha,
            sp.layer > 0,
        );
    }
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

fn spawn_sound(path: String, done: Arc<AtomicBool>) {
    thread::spawn(move || {
        let file = match File::open(&path) {
            Ok(f) => f,
            Err(e) => {
                log_error(&format!("sound open failed: {e}"));
                return;
            }
        };
        let (_stream, handle) = match OutputStream::try_default() {
            Ok(s) => s,
            Err(e) => {
                log_error(&format!("audio output failed: {e}"));
                return;
            }
        };
        let sink = match Sink::try_new(&handle) {
            Ok(s) => s,
            Err(e) => {
                log_error(&format!("audio sink failed: {e}"));
                return;
            }
        };
        match Decoder::new(BufReader::new(file)) {
            Ok(src) => {
                sink.set_volume(0.9);
                sink.append(src);
                while !done.load(Ordering::Relaxed) && !sink.empty() {
                    thread::sleep(Duration::from_millis(20));
                }
            }
            Err(e) => log_error(&format!("sound decode failed: {e}")),
        }
    });
}

fn main() {
    let args = parse_args();

    // Hard watchdog to guarantee exit within 3 seconds.
    thread::spawn(|| {
        thread::sleep(Duration::from_secs_f32(WATCHDOG_S));
        std::process::exit(0);
    });

    unsafe {
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    }

    let class_name: Vec<u16> = "BATREADER_BatFX_Native\0".encode_utf16().collect();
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

    let ex_style = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST;
    let hwnd = unsafe {
        CreateWindowExW(
            ex_style,
            PCWSTR(class_name.as_ptr()),
            PCWSTR(class_name.as_ptr()),
            WS_POPUP,
            args.x,
            args.y,
            args.w,
            args.h,
            None,
            None,
            hinstance,
            None,
        )
    };

    let hwnd = match hwnd {
        Ok(h) if !h.is_invalid() => h,
        _ => {
            log_error("CreateWindowExW failed");
            return;
        }
    };

    unsafe {
        let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);
        let _ = SetWindowPos(
            hwnd,
            HWND_TOPMOST,
            args.x,
            args.y,
            args.w,
            args.h,
            SWP_NOACTIVATE | SWP_SHOWWINDOW | SWP_NOMOVE | SWP_NOSIZE,
        );
    }

    // Create 32-bit premultiplied BGRA DIB section for UpdateLayeredWindow.
    let screen_dc = unsafe { GetDC(None) };
    let mem_dc = unsafe { CreateCompatibleDC(screen_dc) };
    let bmi = BITMAPINFO {
        bmiHeader: BITMAPINFOHEADER {
            biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
            biWidth: args.w,
            biHeight: -args.h, // top-down
            biPlanes: 1,
            biBitCount: 32,
            biCompression: BI_RGB.0,
            ..Default::default()
        },
        ..Default::default()
    };
    let mut bits_ptr: *mut core::ffi::c_void = std::ptr::null_mut();
    let dib = unsafe { CreateDIBSection(mem_dc, &bmi, DIB_RGB_COLORS, &mut bits_ptr, None, 0) };
    let dib = match dib {
        Ok(h) if !h.is_invalid() && !bits_ptr.is_null() => h,
        _ => {
            log_error("CreateDIBSection failed");
            unsafe {
                let _ = DeleteDC(mem_dc);
                ReleaseDC(None, screen_dc);
                let _ = DestroyWindow(hwnd);
            }
            return;
        }
    };
    let old_obj = unsafe { SelectObject(mem_dc, dib) };

    let mut pixmap = match Pixmap::new(args.w as u32, args.h as u32) {
        Some(p) => p,
        None => {
            log_error("Pixmap::new failed");
            return;
        }
    };

    let specs = make_bat_specs(args.w as f32, args.h as f32, args.seed);
    let audio_done = Arc::new(AtomicBool::new(false));
    if let Some(sound_path) = args.sound {
        if PathBuf::from(&sound_path).is_file() {
            spawn_sound(sound_path, audio_done.clone());
        }
    }

    let t0 = Instant::now();
    let target_frame = Duration::from_millis(16); // ~60 fps
    let blend = BLENDFUNCTION {
        BlendOp: AC_SRC_OVER,
        BlendFlags: 0,
        SourceConstantAlpha: 255,
        AlphaFormat: AC_SRC_ALPHA,
    };
    let dst_pt = POINT { x: args.x, y: args.y };
    let size = SIZE { cx: args.w, cy: args.h };
    let src_pt = POINT { x: 0, y: 0 };

    let mut msg = MSG::default();
    loop {
        let frame_start = Instant::now();
        let elapsed = frame_start.duration_since(t0).as_secs_f32();
        if elapsed >= DURATION_S || elapsed >= WATCHDOG_S {
            break;
        }

        unsafe {
            while PeekMessageW(&mut msg, hwnd, 0, 0, PM_REMOVE).as_bool() {
                let _ = TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
        }

        render_frame(&mut pixmap, &specs, args.w as f32, args.h as f32, elapsed);

        // Convert tiny-skia premultiplied RGBA -> premultiplied BGRA into the DIB buffer.
        let src = pixmap.data();
        let dst = unsafe { std::slice::from_raw_parts_mut(bits_ptr as *mut u8, src.len()) };
        for (sp, dp) in src.chunks_exact(4).zip(dst.chunks_exact_mut(4)) {
            dp[0] = sp[2]; // B
            dp[1] = sp[1]; // G
            dp[2] = sp[0]; // R
            dp[3] = sp[3]; // A
        }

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

        let spent = frame_start.elapsed();
        if spent < target_frame {
            thread::sleep(target_frame - spent);
        }
    }

    audio_done.store(true, Ordering::Relaxed);
    unsafe {
        SelectObject(mem_dc, old_obj);
        let _ = DeleteObject(dib);
        let _ = DeleteDC(mem_dc);
        ReleaseDC(None, screen_dc);
        let _ = DestroyWindow(hwnd);
    }
}
