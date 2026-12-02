//! Host statistics for Android/Termux (and any normal Linux host).
//!
//! Android's SELinux policy hides several `/proc` files from Termux, so each
//! metric has a fallback that uses a kernel call instead:
//!
//! * uptime  -> `/proc/uptime`, then `clock_gettime(CLOCK_BOOTTIME)`
//! * load    -> `/proc/loadavg`, then `sysinfo(2)`
//! * address -> UDP route lookup, then `ip`, then `ifconfig`
//! * CPU %   -> `/proc/stat` (unavailable on Android 14+), reported as null

use serde::Serialize;
use std::ffi::{CStr, CString};
use std::fs;
use std::net::UdpSocket;
use std::process::Command;
use std::sync::{Mutex, OnceLock};
use std::thread;

/// Cumulative CPU jiffies from `/proc/stat`.
#[derive(Clone, Copy, Default, Debug)]
pub struct CpuTimes {
    total: u64,
    idle: u64,
}

impl CpuTimes {
    pub fn read() -> Self {
        let Ok(raw) = fs::read_to_string("/proc/stat") else {
            return Self::default();
        };
        let Some(line) = raw.lines().next() else {
            return Self::default();
        };
        let values: Vec<u64> = line
            .split_whitespace()
            .skip(1)
            .filter_map(|v| v.parse().ok())
            .take(8)
            .collect();
        if values.len() < 4 {
            return Self::default();
        }
        // user nice system idle iowait irq softirq steal
        let idle = values[3] + values.get(4).copied().unwrap_or(0);
        Self {
            total: values.iter().sum(),
            idle,
        }
    }

    /// Usage between two samples, or `None` when `/proc/stat` is hidden.
    pub fn usage_since(self, previous: CpuTimes) -> Option<f64> {
        if self.total <= previous.total || self.total - previous.total < 20 {
            return self.usage_since_boot();
        }
        let delta_total = (self.total - previous.total) as f64;
        let delta_idle = self.idle.saturating_sub(previous.idle) as f64;
        Some(((delta_total - delta_idle) / delta_total * 100.0).clamp(0.0, 100.0))
    }

    fn usage_since_boot(self) -> Option<f64> {
        if self.total == 0 {
            return None;
        }
        let busy = (self.total.saturating_sub(self.idle)) as f64;
        Some((busy / self.total as f64 * 100.0).clamp(0.0, 100.0))
    }
}

#[derive(Serialize)]
pub struct Stats {
    /// `null` on Android, where `/proc/stat` is restricted.
    pub cpu_percent: Option<f64>,
    pub cpu_cores: usize,
    pub cpu_freq_mhz: Option<u64>,
    pub load1: f64,
    pub load5: f64,
    pub load15: f64,
    pub mem_total: u64,
    pub mem_used: u64,
    pub mem_available: u64,
    pub mem_percent: f64,
    pub swap_total: u64,
    pub swap_used: u64,
    pub disk_total: u64,
    pub disk_used: u64,
    pub disk_percent: f64,
    pub uptime_secs: u64,
    pub hostname: String,
    pub device: String,
    pub android: String,
    pub ip: String,
    pub user: String,
    pub fastfetch: Vec<String>,
    pub kernel: String,
    pub packages: u64,
    pub shell: String,
    pub resolution: String,
    pub cpu_model: String,
    pub gpu: String,
    pub battery_percent: Option<u64>,
    pub battery_status: String,
    pub temperature_c: Option<f64>,
    pub timestamp: u64,
}

fn read_u64_file(path: &str) -> Option<u64> {
    fs::read_to_string(path)
        .ok()?
        .trim()
        .parse::<f64>()
        .ok()
        .map(|v| v as u64)
}

/// `(total, available, swap_total, swap_free)` in bytes.
fn memory() -> (u64, u64, u64, u64) {
    let Ok(raw) = fs::read_to_string("/proc/meminfo") else {
        return (0, 0, 0, 0);
    };
    let mut total = 0u64;
    let mut available = 0u64;
    let mut swap_total = 0u64;
    let mut swap_free = 0u64;
    for line in raw.lines() {
        let mut parts = line.split_whitespace();
        let key = parts.next().unwrap_or("");
        let value = parts
            .next()
            .and_then(|v| v.parse::<u64>().ok())
            .unwrap_or(0)
            * 1024;
        match key {
            "MemTotal:" => total = value,
            "MemAvailable:" => available = value,
            "SwapTotal:" => swap_total = value,
            "SwapFree:" => swap_free = value,
            _ => {}
        }
    }
    (total, available, swap_total, swap_free)
}

/// `(total, used, percent)` in bytes for the filesystem holding `path`.
pub fn disk(path: &str) -> (u64, u64, f64) {
    let Ok(c_path) = CString::new(path) else {
        return (0, 0, 0.0);
    };
    // SAFETY: statvfs only writes to the struct we own.
    let mut stat: libc::statvfs = unsafe { std::mem::zeroed() };
    if unsafe { libc::statvfs(c_path.as_ptr(), &mut stat) } != 0 {
        return (0, 0, 0.0);
    }
    let block = stat.f_frsize as u64;
    let total = (stat.f_blocks as u64).saturating_mul(block);
    let free = (stat.f_bavail as u64).saturating_mul(block);
    let used = total.saturating_sub(free);
    let percent = if total == 0 {
        0.0
    } else {
        used as f64 / total as f64 * 100.0
    };
    (total, used, percent)
}

fn uptime_secs() -> u64 {
    if let Ok(raw) = fs::read_to_string("/proc/uptime") {
        if let Some(value) = raw
            .split_whitespace()
            .next()
            .and_then(|v| v.parse::<f64>().ok())
        {
            return value as u64;
        }
    }
    boottime_seconds()
}

fn boottime_seconds() -> u64 {
    // SAFETY: clock_gettime writes a timespec we own.
    let mut ts = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    let result = unsafe { libc::clock_gettime(libc::CLOCK_BOOTTIME, &mut ts) };
    if result == 0 {
        ts.tv_sec.max(0) as u64
    } else {
        0
    }
}

fn load_average() -> (f64, f64, f64) {
    if let Ok(raw) = fs::read_to_string("/proc/loadavg") {
        let values: Vec<f64> = raw
            .split_whitespace()
            .take(3)
            .filter_map(|v| v.parse().ok())
            .collect();
        if values.len() == 3 {
            return (values[0], values[1], values[2]);
        }
    }
    // Android hides /proc/loadavg but still fills struct sysinfo.
    // SAFETY: sysinfo writes to the struct we own.
    let mut info: libc::sysinfo = unsafe { std::mem::zeroed() };
    if unsafe { libc::sysinfo(&mut info) } == 0 {
        // The kernel scales loads by 65536 on modern Linux.
        let scale = 65536.0;
        return (
            info.loads[0] as f64 / scale,
            info.loads[1] as f64 / scale,
            info.loads[2] as f64 / scale,
        );
    }
    (0.0, 0.0, 0.0)
}

fn cpu_frequency_mhz() -> Option<u64> {
    let khz = read_u64_file("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq")?;
    Some((khz / 1000).max(1))
}

fn hostname() -> String {
    if let Ok(value) = fs::read_to_string("/proc/sys/kernel/hostname") {
        let value = value.trim();
        if !value.is_empty() {
            return value.to_string();
        }
    }
    getprop("net.hostname").unwrap_or_else(|| "termux".to_string())
}

fn getprop(key: &str) -> Option<String> {
    let output = Command::new("getprop").arg(key).output().ok()?;
    if !output.status.success() {
        return None;
    }
    let value = String::from_utf8_lossy(&output.stdout).trim().to_string();
    if value.is_empty() {
        None
    } else {
        Some(value)
    }
}

fn device_name() -> String {
    let manufacturer = getprop("ro.product.manufacturer").unwrap_or_default();
    let model = getprop("ro.product.model").unwrap_or_default();
    match (manufacturer.is_empty(), model.is_empty()) {
        (false, false) => format!("{manufacturer} {model}"),
        (true, false) => model,
        _ => hostname(),
    }
}

fn android_version() -> String {
    match getprop("ro.build.version.release") {
        Some(release) => format!("Android {release}"),
        None => format!("Linux {}", std::env::consts::ARCH),
    }
}

/// Run fastfetch on the phone and keep its plain-text rows for a short while.
/// The web panel refreshes every 10 seconds; fastfetch takes ~0.4 s, so a
/// 30-second cache keeps the page live without spawning it on every poll.
fn fastfetch_lines() -> Vec<String> {
    static CACHE: OnceLock<Mutex<Option<(std::time::Instant, Vec<String>)>>> = OnceLock::new();
    let cache = CACHE.get_or_init(|| Mutex::new(None));
    if let Ok(guard) = cache.lock() {
        if let Some((at, lines)) = guard.as_ref() {
            if at.elapsed() < std::time::Duration::from_secs(30) {
                return lines.clone();
            }
        }
    }
    let lines = run_fastfetch();
    if !lines.is_empty() {
        if let Ok(mut guard) = cache.lock() {
            *guard = Some((std::time::Instant::now(), lines.clone()));
        }
    }
    lines
}

fn bash_version() -> Option<String> {
    static VERSION: OnceLock<Option<String>> = OnceLock::new();
    VERSION
        .get_or_init(|| {
            Command::new("bash")
                .args(["-c", "printf %s \"$BASH_VERSION\""])
                .output()
                .ok()
                .filter(|output| output.status.success())
                .map(|output| String::from_utf8_lossy(&output.stdout).trim().to_string())
                .filter(|value| !value.is_empty())
        })
        .clone()
}

fn strip_ansi(input: &str) -> String {
    let mut output = String::with_capacity(input.len());
    let mut chars = input.chars().peekable();
    while let Some(ch) = chars.next() {
        if ch != '\u{1b}' {
            output.push(ch);
            continue;
        }
        match chars.next() {
            Some('[') => {
                while let Some(next) = chars.next() {
                    if next.is_ascii_alphabetic() {
                        break;
                    }
                }
            }
            Some(_) => {}
            None => break,
        }
    }
    output
}

fn run_fastfetch() -> Vec<String> {
    let Ok(output) = Command::new("fastfetch")
        .args(["--logo", "none", "--pipe"])
        .output()
    else {
        return Vec::new();
    };
    if !output.status.success() {
        return Vec::new();
    }
    let shell_name = login_shell();
    let shell = match bash_version() {
        Some(version) => {
            let short = version.split('(').next().unwrap_or("").trim();
            if short.is_empty() { shell_name } else { format!("{shell_name} {short}") }
        }
        None => shell_name,
    };
    String::from_utf8_lossy(&output.stdout)
        .lines()
        .map(strip_ansi)
        // Different fastfetch versions separate labels with ": " or "~>".
        .map(|line| line.replace("~>", ": "))
        .map(|line| line.trim_end().to_string())
        .filter(|line| !line.trim().is_empty())
        .filter(|line| !line.trim_start().starts_with("Terminal Font:"))
        .map(|line| {
            if line.trim_start().starts_with("Shell:") {
                format!("Shell: {shell}")
            } else if line.trim_start().starts_with("Terminal:") {
                "Terminal: web over Tailscale".to_string()
            } else {
                line
            }
        })
        .collect()
}

fn kernel_version() -> String {
    if let Ok(raw) = fs::read_to_string("/proc/version") {
        let mut parts = raw.split_whitespace();
        if let (Some(system), Some(version)) = (parts.next(), parts.nth(1)) {
            return format!("{system} {version}");
        }
    }
    // Android 14 blocks /proc/version for apps, but uname(2) still works.
    // SAFETY: uname only writes to the struct we own.
    let mut info: libc::utsname = unsafe { std::mem::zeroed() };
    if unsafe { libc::uname(&mut info) } == 0 {
        // SAFETY: the kernel fills these fixed C strings before returning.
        let system = unsafe { CStr::from_ptr(info.sysname.as_ptr()) }
            .to_string_lossy()
            .into_owned();
        let release = unsafe { CStr::from_ptr(info.release.as_ptr()) }
            .to_string_lossy()
            .into_owned();
        if !release.is_empty() {
            return format!("{system} {release}");
        }
    }
    format!("Linux {}", std::env::consts::ARCH)
}

/// Count installed dpkg packages once; Termux keeps the usual status file.
fn package_count() -> u64 {
    static COUNT: OnceLock<u64> = OnceLock::new();
    *COUNT.get_or_init(|| {
        let prefix = std::env::var("PREFIX")
            .unwrap_or_else(|_| "/data/data/com.termux/files/usr".to_string());
        let path = format!("{prefix}/var/lib/dpkg/status");
        fs::read_to_string(path)
            .map(|raw| raw.lines().filter(|line| line.starts_with("Package: ")).count() as u64)
            .unwrap_or(0)
    })
}

fn current_user() -> String {
    static USER: OnceLock<String> = OnceLock::new();
    USER.get_or_init(|| {
        if let Ok(user) = std::env::var("USER") {
            if !user.is_empty() {
                return user;
            }
        }
        Command::new("whoami")
            .output()
            .ok()
            .filter(|output| output.status.success())
            .map(|output| String::from_utf8_lossy(&output.stdout).trim().to_string())
            .filter(|user| !user.is_empty())
            .unwrap_or_else(|| "termux".to_string())
    })
    .clone()
}

fn login_shell() -> String {
    std::env::var("SHELL")
        .ok()
        .and_then(|path| path.rsplit('/').next().map(|s| s.to_string()))
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "bash".to_string())
}

/// Ask Android's window manager for the panel size, once per process.
fn screen_resolution() -> String {
    static RESOLUTION: OnceLock<String> = OnceLock::new();
    RESOLUTION
        .get_or_init(|| {
            for command in ["wm", "/system/bin/wm"] {
                let Ok(output) = Command::new(command).arg("size").output() else {
                    continue;
                };
                if !output.status.success() {
                    continue;
                }
                let text = String::from_utf8_lossy(&output.stdout);
                let mut physical = None;
                for line in text.lines() {
                    if let Some(size) = line.split("Physical size:").nth(1) {
                        physical = Some(size.trim().to_string());
                    }
                    if let Some(size) = line.split("Override size:").nth(1) {
                        physical = Some(size.trim().to_string());
                    }
                }
                if let Some(size) = physical.filter(|s| !s.is_empty()) {
                    return size;
                }
            }
            "unknown".to_string()
        })
        .clone()
}

fn cpu_model() -> String {
    if let Ok(raw) = fs::read_to_string("/proc/cpuinfo") {
        for line in raw.lines() {
            for key in ["Hardware", "model name", "Processor"] {
                if let Some(value) = line.strip_prefix(&format!("{key}")) {
                    let value = value.trim_start_matches([' ', ':', '\t']).trim();
                    if !value.is_empty() {
                        return value.to_string();
                    }
                }
            }
        }
    }
    getprop("ro.board.platform").unwrap_or_else(|| "unknown".to_string())
}

fn gpu_name() -> String {
    for key in ["ro.hardware.vulkan", "ro.hardware.egl", "ro.opengles.version"] {
        if let Some(value) = getprop(key) {
            return value;
        }
    }
    "unknown".to_string()
}

fn battery() -> (Option<u64>, String) {
    let percent = read_u64_file("/sys/class/power_supply/battery/capacity")
        .filter(|value| *value <= 100);
    let status = fs::read_to_string("/sys/class/power_supply/battery/status")
        .map(|value| value.trim().to_string())
        .unwrap_or_default();
    (percent, status)
}

/// UDP `connect` performs a route lookup without sending a packet, which is
/// the only address discovery method available to an Android app.
fn route_ip() -> Option<String> {
    let socket = UdpSocket::bind("0.0.0.0:0").ok()?;
    socket.connect("100.100.100.100:41641").ok()?;
    let ip = socket.local_addr().ok()?.ip();
    if ip.is_loopback() || ip.is_unspecified() {
        None
    } else {
        Some(ip.to_string())
    }
}

fn command_ip() -> Option<String> {
    let output = Command::new("ip")
        .args(["-o", "-4", "addr", "show", "scope", "global"])
        .output()
        .ok()?;
    for line in String::from_utf8_lossy(&output.stdout).lines() {
        if let Some(index) = line.find("inet ") {
            if let Some(addr) = line[index + 5..].split_whitespace().next() {
                return Some(addr.split('/').next().unwrap_or(addr).to_string());
            }
        }
    }
    None
}

fn device_ip() -> String {
    route_ip()
        .or_else(command_ip)
        .unwrap_or_else(|| "unavailable".to_string())
}

fn temperature() -> Option<f64> {
    for zone in 0..6 {
        let base = format!("/sys/class/thermal/thermal_zone{zone}");
        let kind = fs::read_to_string(format!("{base}/type"))
            .unwrap_or_default()
            .trim()
            .to_lowercase();
        if !(kind.contains("cpu") || kind.contains("soc") || kind.contains("tsens")) {
            continue;
        }
        if let Some(raw) = read_u64_file(&format!("{base}/temp")) {
            let celsius = raw as f64 / 1000.0;
            if (5.0..=120.0).contains(&celsius) {
                return Some((celsius * 10.0).round() / 10.0);
            }
        }
    }
    None
}

/// Build a full snapshot. `previous` is the CPU sample from the last request so
/// the percentage reflects the interval between polls rather than boot time.
pub fn snapshot(previous: CpuTimes) -> (Stats, CpuTimes) {
    let cpu = CpuTimes::read();
    let (mem_total, mem_available, swap_total, swap_free) = memory();
    let home = std::env::var("HOME").unwrap_or_else(|_| "/".to_string());
    let (disk_total, disk_used, disk_percent) = disk(&home);
    let used = mem_total.saturating_sub(mem_available);
    let (load1, load5, load15) = load_average();
    let cpu_percent = cpu.usage_since(previous).map(|p| (p * 10.0).round() / 10.0);

    let stats = Stats {
        cpu_percent,
        cpu_cores: thread::available_parallelism()
            .map(|n| n.get())
            .unwrap_or(1),
        cpu_freq_mhz: cpu_frequency_mhz(),
        load1,
        load5,
        load15,
        mem_total,
        mem_used: used,
        mem_available,
        mem_percent: if mem_total == 0 {
            0.0
        } else {
            (used as f64 / mem_total as f64 * 1000.0).round() / 10.0
        },
        swap_total,
        swap_used: swap_total.saturating_sub(swap_free),
        disk_total,
        disk_used,
        disk_percent: (disk_percent * 10.0).round() / 10.0,
        uptime_secs: uptime_secs(),
        hostname: hostname(),
        device: device_name(),
        android: android_version(),
        ip: device_ip(),
        user: current_user(),
        fastfetch: fastfetch_lines(),
        kernel: kernel_version(),
        packages: package_count(),
        shell: login_shell(),
        resolution: screen_resolution(),
        cpu_model: cpu_model(),
        gpu: gpu_name(),
        battery_percent: battery().0,
        battery_status: battery().1,
        temperature_c: temperature(),
        timestamp: std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0),
    };
    (stats, cpu)
}
