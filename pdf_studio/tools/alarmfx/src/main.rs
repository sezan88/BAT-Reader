#![windows_subsystem = "windows"]

use std::env;
use std::fs::{self, File, OpenOptions};
use std::io::{BufReader, Write};
use std::path::PathBuf;
use std::thread;
use std::time::Duration;

use rodio::{Decoder, OutputStream, Sink};

const WATCHDOG_S: u64 = 30;

fn log_error(msg: &str) {
    let home = env::var("USERPROFILE")
        .or_else(|_| env::var("HOME"))
        .unwrap_or_else(|_| ".".to_string());
    let dir = PathBuf::from(home).join(".pdf_studio");
    let _ = fs::create_dir_all(&dir);
    let path = dir.join("alarmfx.log");
    if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(path) {
        let _ = writeln!(f, "{}", msg);
    }
}

fn run() -> Result<(), String> {
    let args: Vec<String> = env::args().collect();
    if args.len() != 2 {
        return Err(format!("expected 1 argument (sound path), got {}", args.len().saturating_sub(1)));
    }
    let sound_path = &args[1];
    let file = File::open(sound_path).map_err(|e| format!("open failed '{}': {}", sound_path, e))?;
    let (_stream, handle) =
        OutputStream::try_default().map_err(|e| format!("audio output failed: {}", e))?;
    let sink = Sink::try_new(&handle).map_err(|e| format!("audio sink failed: {}", e))?;
    let source =
        Decoder::new(BufReader::new(file)).map_err(|e| format!("decode failed: {}", e))?;
    sink.set_volume(1.0);
    sink.append(source);
    sink.sleep_until_end();
    Ok(())
}

fn main() {
    thread::spawn(|| {
        thread::sleep(Duration::from_secs(WATCHDOG_S));
        log_error("watchdog timeout reached (30s); exiting");
        std::process::exit(1);
    });

    if let Err(err) = run() {
        log_error(&err);
        std::process::exit(1);
    }
}
