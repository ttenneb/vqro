//! Small RFC3339/epoch-ms boundary, without adding a date/time dependency.
use anyhow::{Result, bail};

pub(super) fn parse_time(value: &str) -> Result<u64> {
    if !value.is_empty() && value.bytes().all(|b| b.is_ascii_digit()) {
        return Ok(value.parse()?);
    }
    let invalid =
        || anyhow::anyhow!("time requires epoch milliseconds or RFC3339 with a known UTC offset");
    if !value.is_ascii() || value.len() < 20 {
        return Err(invalid());
    }
    let bytes = value.as_bytes();
    if bytes[4] != b'-'
        || bytes[7] != b'-'
        || !matches!(bytes[10], b'T' | b't')
        || bytes[13] != b':'
        || bytes[16] != b':'
    {
        return Err(invalid());
    }
    let num = |start: usize, end: usize| -> Result<i64> {
        let part = &value[start..end];
        if !part.bytes().all(|b| b.is_ascii_digit()) {
            return Err(invalid());
        }
        Ok(part.parse()?)
    };
    let (year, month, day, hour, minute, second) = (
        num(0, 4)?,
        num(5, 7)?,
        num(8, 10)?,
        num(11, 13)?,
        num(14, 16)?,
        num(17, 19)?,
    );
    let leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    let days = match month {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 => {
            if leap {
                29
            } else {
                28
            }
        }
        _ => 0,
    };
    if year < 1970 || day < 1 || day > days || hour > 23 || minute > 59 || second > 59 {
        return Err(invalid());
    }
    let mut pos = 19;
    let mut ms = 0;
    if bytes.get(pos) == Some(&b'.') {
        pos += 1;
        let start = pos;
        while bytes.get(pos).is_some_and(u8::is_ascii_digit) {
            pos += 1;
        }
        if pos == start || pos - start > 9 {
            return Err(invalid());
        }
        let fraction = &value[start..pos];
        ms = fraction[..fraction.len().min(3)].parse::<i64>()?
            * 10i64.pow(3 - fraction.len().min(3) as u32);
    }
    let offset = match &value[pos..] {
        "Z" | "z" => 0,
        suffix
            if suffix.len() == 6
                && matches!(suffix.as_bytes()[0], b'+' | b'-')
                && suffix.as_bytes()[3] == b':' =>
        {
            if suffix == "-00:00" {
                return Err(invalid());
            }
            let h = num(pos + 1, pos + 3)?;
            let m = num(pos + 4, pos + 6)?;
            if h > 23 || m > 59 {
                return Err(invalid());
            }
            (h * 60 + m) * 60 * if suffix.starts_with('-') { -1 } else { 1 }
        }
        _ => return Err(invalid()),
    };
    // Gregorian civil date -> days since 1970-01-01.
    let y = year - i64::from(month <= 2);
    let era = y / 400;
    let yoe = y - era * 400;
    let mp = month + if month > 2 { -3 } else { 9 };
    let doy = (153 * mp + 2) / 5 + day - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    let days = era * 146097 + doe - 719468;
    let result = ((days * 24 + hour) * 3600 + minute * 60 + second - offset) * 1000 + ms;
    if result < 0 {
        bail!("time precedes Unix epoch");
    }
    Ok(result as u64)
}

pub(super) fn local_time(ms: u64) -> String {
    let Ok(seconds) = libc::time_t::try_from(ms / 1000) else {
        return format!("{ms}ms");
    };
    // Thread-safe platform C-runtime conversion; do not mutate TZ/process environment.
    let mut local = std::mem::MaybeUninit::<libc::tm>::uninit();
    #[cfg(unix)]
    let ok = unsafe { !libc::localtime_r(&seconds, local.as_mut_ptr()).is_null() };
    #[cfg(windows)]
    let ok = unsafe { libc::localtime_s(local.as_mut_ptr(), &seconds) == 0 };
    if !ok {
        return format!("{ms}ms");
    }
    let t = unsafe { local.assume_init() };
    format!(
        "{:04}-{:02}-{:02}T{:02}:{:02}:{:02}.{:03}(local)",
        t.tm_year + 1900,
        t.tm_mon + 1,
        t.tm_mday,
        t.tm_hour,
        t.tm_min,
        t.tm_sec,
        ms % 1000
    )
}
