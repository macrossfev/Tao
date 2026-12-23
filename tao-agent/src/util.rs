//! 小工具函数：ISO8601 时间戳等。

use std::time::{SystemTime, UNIX_EPOCH};

/// UNIX epoch 天数 -> (年, 月, 日)。Howard Hinnant 的 civil_from_days 算法。
fn civil_from_days(z: i64) -> (i64, u32, u32) {
    let z = z + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64; // [0, 146096]
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365; // [0, 399]
    let y = yoe as i64 + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100); // [0, 365]
    let mp = (5 * doy + 2) / 153; // [0, 11]
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32; // [1, 31]
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32; // [1, 12]
    (if m <= 2 { y + 1 } else { y }, m, d)
}

/// 当前 UTC 时间的 ISO8601 字符串（毫秒精度），如 `2026-12-13T03:09:00.123Z`。
pub fn iso8601_now() -> String {
    let d = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default();
    let secs = d.as_secs();
    let millis = d.subsec_millis();
    let days = (secs / 86_400) as i64;
    let rem = secs % 86_400;
    let (y, m, day) = civil_from_days(days);
    format!(
        "{:04}-{:02}-{:02}T{:02}:{:02}:{:02}.{:03}Z",
        y,
        m,
        day,
        rem / 3600,
        (rem % 3600) / 60,
        rem % 60,
        millis
    )
}

/// 文件名用的时间戳标签，如 `20261213-111500`。
pub fn tag_now() -> String {
    let d = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default();
    let secs = d.as_secs();
    let days = (secs / 86_400) as i64;
    let rem = secs % 86_400;
    let (y, m, day) = civil_from_days(days);
    format!(
        "{:04}{:02}{:02}-{:02}{:02}{:02}",
        y,
        m,
        day,
        rem / 3600,
        (rem % 3600) / 60,
        rem % 60
    )
}

/// 新会话号（UUID v4 形状，与 claude 同源约定——session_path_by_id 只认
/// UUID 文件名）。优先读内核随机源；读不到退时间戳＋进程号拼装。
pub fn new_session_id() -> String {
    if let Ok(raw) = std::fs::read_to_string("/proc/sys/kernel/random/uuid") {
        let t = raw.trim().to_string();
        if t.len() == 36 && t.as_bytes()[8] == b'-' {
            return t;
        }
    }
    let d = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default();
    let nanos = d.as_nanos();
    let pid = std::process::id() as u128;
    let mut hex = format!("{:032x}{:08x}", nanos, pid);
    hex.truncate(32);
    let b: Vec<char> = hex.chars().collect();
    format!(
        "{}-{}-{}-{}-{}",
        b[0..8].iter().collect::<String>(),
        b[8..12].iter().collect::<String>(),
        b[12..16].iter().collect::<String>(),
        b[16..20].iter().collect::<String>(),
        b[20..32].iter().collect::<String>(),
    )
}

/// 同目录轮换出的新会话文件路径：`<旧文件目录>/<新会话号>.jsonl`。
pub fn rotate_session_path(old: &std::path::Path) -> std::path::PathBuf {
    let dir = old
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .map(|p| p.to_path_buf())
        .unwrap_or_else(|| std::path::PathBuf::from("."));
    dir.join(format!("{}.jsonl", new_session_id()))
}

/// 标准 base64 编码（DEV-TAO-4：Read 工具图片块用；零额外依赖实现）。
pub fn base64_encode(data: &[u8]) -> String {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(data.len().div_ceil(3) * 4);
    for chunk in data.chunks(3) {
        let b0 = chunk[0] as u32;
        let b1 = *chunk.get(1).unwrap_or(&0) as u32;
        let b2 = *chunk.get(2).unwrap_or(&0) as u32;
        let n = (b0 << 16) | (b1 << 8) | b2;
        out.push(TABLE[(n >> 18) as usize & 63] as char);
        out.push(TABLE[(n >> 12) as usize & 63] as char);
        out.push(if chunk.len() > 1 { TABLE[(n >> 6) as usize & 63] as char } else { '=' });
        out.push(if chunk.len() > 2 { TABLE[n as usize & 63] as char } else { '=' });
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_civil_from_days_epoch() {
        // 1970-01-01
        assert_eq!(civil_from_days(0), (1970, 1, 1));
        // 2026-12-13 是 epoch 天数 20800（2026-01-01=20454，+346 天）
        let days = 20_800;
        assert_eq!(civil_from_days(days), (2026, 12, 13));
        // 交叉验证：20800 天的 epoch 秒是 1797120000 = 2026-12-13T00:00:00Z
        assert_eq!(20_800 * 86_400, 1_797_120_000);
        // 闰年 2024-02-29：2024-01-01=19723 天，+31+28 = 19782
        assert_eq!(civil_from_days(19_782), (2024, 2, 29));
    }

    #[test]
    fn test_iso8601_format() {
        let s = iso8601_now();
        // 形如 2026-12-13T03:09:00.123Z，长度固定 24
        assert_eq!(s.len(), 24, "got: {}", s);
        assert!(s.ends_with('Z'));
        assert_eq!(&s[4..5], "-");
        assert_eq!(&s[10..11], "T");
    }

    #[test]
    fn test_new_session_id_uuid_shape() {
        let a = new_session_id();
        let r = regex_shape_check(&a);
        assert!(r, "got: {}", a);
        let b = new_session_id();
        assert!(regex_shape_check(&b));
        assert_ne!(a, b, "两次生成不应相同");
    }

    fn regex_shape_check(s: &str) -> bool {
        let bytes = s.as_bytes();
        if s.len() != 36 {
            return false;
        }
        for (i, c) in bytes.iter().enumerate() {
            match i {
                8 | 13 | 18 | 23 => {
                    if *c != b'-' {
                        return false;
                    }
                }
                _ => {
                    if !c.is_ascii_hexdigit() {
                        return false;
                    }
                }
            }
        }
        true
    }

    #[test]
    fn test_rotate_session_path_same_dir_new_name() {
        let old = std::path::PathBuf::from("/tmp/tao-rot/aaaa-bbbb.jsonl");
        let new = rotate_session_path(&old);
        assert_eq!(new.parent(), old.parent(), "留在同目录");
        let name = new.file_name().unwrap().to_string_lossy().to_string();
        assert!(name.ends_with(".jsonl"));
        assert!(name.len() == 36 + 6, "got: {}", name);
        assert_ne!(new, old);
    }

    #[test]
    fn test_base64_encode() {
        assert_eq!(base64_encode(b""), "");
        assert_eq!(base64_encode(b"f"), "Zg==");
        assert_eq!(base64_encode(b"fo"), "Zm8=");
        assert_eq!(base64_encode(b"foo"), "Zm9v");
        assert_eq!(base64_encode(b"foobar"), "Zm9vYmFy");
        // RFC 4648 二进制向量：0xfbff → "+/8="；0x000000 → "AAAA"
        assert_eq!(base64_encode(&[0xfb, 0xff]), "+/8=");
        assert_eq!(base64_encode(&[0x00, 0x00, 0x00]), "AAAA");
    }
}
