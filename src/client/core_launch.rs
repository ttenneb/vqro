//! Internal launch mechanism, not a workspace-process supervisor.
use serde::{Deserialize, Serialize};
#[cfg(target_os = "linux")]
use std::ffi::OsStr;
use std::{
    ffi::OsString,
    io,
    path::Path,
    process::{Command, Stdio},
};

pub const LIMITED_ENV: &str = "VQRO_CORE_CALLER_ISOLATION_LIMITED";

#[derive(Debug, Serialize, Deserialize)]
pub struct Report {
    pub pid: u32,
    pub mechanism: String,
    pub caller_isolation_limited: bool,
}

/// stdout belongs to the short-lived launcher report, never to the core.
pub fn launch(argv: Vec<OsString>, log: Option<&Path>) -> io::Result<Report> {
    let (program, args) = argv
        .split_first()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "missing detached program"))?;
    #[cfg(target_os = "linux")]
    if user_manager_available() {
        return launch_user_service(program, args, log);
    }
    // The first fork is the existing __detach intermediate. It becomes a session leader;
    // the second fork below leaves the core neither a caller child nor a session leader.
    // SAFETY: setsid changes this short-lived intermediate's session; no borrowed memory.
    if unsafe { libc::setsid() } == -1 {
        return Err(io::Error::last_os_error());
    }
    let mut child = Command::new(program);
    child
        .args(args)
        .env(LIMITED_ENV, "1")
        .env_remove("VQRO_TUI_LAYOUT")
        .env_remove("VQRO_HOST_CONTEXT")
        .env_remove("VQRO_OBSERVATION_CONTEXT")
        .env_remove("VQRO_SOCKET_SOURCE")
        .env_remove("VQRO_INSTALL_LOCKED")
        .stdin(Stdio::null());
    redirect(&mut child, log)?;
    let pid = child.spawn()?.id();
    Ok(Report {
        pid,
        mechanism: "session-detach".into(),
        caller_isolation_limited: true,
    })
}

fn redirect(command: &mut Command, log: Option<&Path>) -> io::Result<()> {
    if let Some(path) = log {
        let file = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(path)?;
        command.stdout(file.try_clone()?).stderr(file);
    } else {
        command.stdout(Stdio::null()).stderr(Stdio::null());
    }
    Ok(())
}

#[cfg(target_os = "linux")]
fn user_manager_available() -> bool {
    // Read-only, and no environment values are printed or fetched. Only a pre-submission
    // absence/unreachable manager selects the visibly limited session fallback.
    Command::new("systemctl")
        .args(["--user", "show", "--property=Version", "--value"])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .is_ok_and(|status| status.success())
}

#[cfg(target_os = "linux")]
fn service_args(
    unit: &str,
    program: &OsStr,
    args: &[OsString],
    log: Option<&Path>,
    cwd: &Path,
    environment: impl IntoIterator<Item = OsString>,
) -> io::Result<Vec<OsString>> {
    let mut result: Vec<OsString> = [
        "--user",
        "--quiet",
        "--collect",
        "--service-type=exec",
        "--expand-environment=no",
        // Do not kill backend-owned descendants when the main core exits. The core already
        // shuts down its own supervised extensions; this service adds no restart policy.
        "--property=Restart=no",
        "--property=KillMode=process",
        "--property=StandardInput=null",
    ]
    .into_iter()
    .map(Into::into)
    .collect();
    result.push(format!("--unit={unit}").into());
    result.push(format!("--working-directory={}", utf8_literal(cwd.as_os_str())?).into());
    for stream in ["StandardOutput", "StandardError"] {
        result.push(
            match log {
                Some(path) => format!(
                    "--property={stream}=append:{}",
                    utf8_literal(path.as_os_str())?
                ),
                None => format!("--property={stream}=null"),
            }
            .into(),
        );
    }
    // --setenv=NAME copies the launcher's value without exposing it in argv or changing
    // the global manager environment. Remove an inherited limited-fallback marker.
    let stripped = [
        LIMITED_ENV,
        "VQRO_TUI_LAYOUT",
        "VQRO_HOST_CONTEXT",
        "VQRO_OBSERVATION_CONTEXT",
        "VQRO_SOCKET_SOURCE",
        "VQRO_INSTALL_LOCKED",
    ];
    result.push(format!("--property=UnsetEnvironment={}", stripped.join(" ")).into());
    for key in environment {
        if !stripped.iter().any(|name| key == *name) {
            let mut option = OsString::from("--setenv=");
            option.push(key);
            result.push(option);
        }
    }
    result.push("--".into());
    result.push(utf8_literal(program)?.into());
    for arg in args {
        result.push(utf8_literal(arg)?.into());
    }
    Ok(result)
}

#[cfg(target_os = "linux")]
fn utf8_literal(value: &OsStr) -> io::Result<String> {
    // D-Bus properties/argv are literal, not unit-file text. The manager escapes
    // specifiers when persisting them; doubling '%' here would change the data.
    value.to_str().map(str::to_owned).ok_or_else(|| {
        io::Error::new(
            io::ErrorKind::InvalidInput,
            "user-service launch requires UTF-8 paths/arguments",
        )
    })
}

#[cfg(target_os = "linux")]
fn launch_user_service(
    program: &OsStr,
    args: &[OsString],
    log: Option<&Path>,
) -> io::Result<Report> {
    let stamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_err(io::Error::other)?
        .as_nanos();
    let unit = format!("vqro-core-{}-{stamp}.service", std::process::id());
    let absolute_log = log.map(Path::canonicalize).transpose()?;
    let mut arguments = service_args(
        &unit,
        program,
        args,
        absolute_log.as_deref(),
        &std::env::current_dir()?,
        std::env::vars_os().map(|(k, _)| k),
    )?;
    let status_text = std::fs::read_to_string("/proc/self/status")?;
    let mask = status_text
        .lines()
        .find_map(|line| line.strip_prefix("Umask:"))
        .map(str::trim)
        .filter(|mask| !mask.is_empty() && mask.chars().all(|c| ('0'..='7').contains(&c)))
        .ok_or_else(|| io::Error::other("cannot identify caller umask before core launch"))?;
    // Properties precede the -- program separator; retain the caller's file-creation mode.
    arguments.insert(0, format!("--property=UMask={mask}").into());
    // Any error after this submission is an uncertain/failed start, never permission to
    // replay with a session fallback. Readiness and state/image verification remain callers' work.
    let status = Command::new("systemd-run")
        .args(arguments)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .status()?;
    if !status.success() {
        return Err(io::Error::other(format!(
            "core user-service launch failed ({status}); no fallback/replay"
        )));
    }
    let output = Command::new("systemctl")
        .args(["--user", "show", &unit, "--property=MainPID", "--value"])
        .stdin(Stdio::null())
        .output()?;
    let pid = std::str::from_utf8(&output.stdout)
        .ok()
        .and_then(|s| s.trim().parse::<u32>().ok())
        .filter(|pid| *pid > 0);
    if !output.status.success() || pid.is_none() {
        return Err(io::Error::other(format!("core user-service {unit} was submitted but its PID is unconfirmed; inspect status/logs; no replay")));
    }
    Ok(Report {
        pid: pid.unwrap(),
        mechanism: "user-service".into(),
        caller_isolation_limited: false,
    })
}

#[cfg(all(test, target_os = "linux"))]
mod tests {
    use super::*;
    #[test]
    fn launch_arguments_preserve_data_and_backend_lifetime_without_secrets_in_argv() {
        let args = service_args(
            "vqro-test.service",
            OsStr::new("/private/a %n/bin/vqro"),
            &["serve".into(), "$literal ; 'quoted' %u".into()],
            Some(Path::new("/private/a %n/serve.log")),
            Path::new("/private/work %n"),
            [
                "HOME".into(),
                "PATH".into(),
                "TOKEN".into(),
                LIMITED_ENV.into(),
                "VQRO_HOST_CONTEXT".into(),
                "VQRO_OBSERVATION_CONTEXT".into(),
                "VQRO_TUI_LAYOUT".into(),
            ],
        )
        .unwrap();
        let text: Vec<_> = args.iter().map(|x| x.to_str().unwrap()).collect();
        for flag in [
            "--user",
            "--service-type=exec",
            "--expand-environment=no",
            "--property=Restart=no",
            "--property=KillMode=process",
            "--setenv=HOME",
            "--setenv=TOKEN",
            "--property=StandardOutput=append:/private/a %n/serve.log",
        ] {
            assert!(text.contains(&flag), "missing {flag}");
        }
        for name in [
            LIMITED_ENV,
            "VQRO_HOST_CONTEXT",
            "VQRO_OBSERVATION_CONTEXT",
            "VQRO_TUI_LAYOUT",
            "VQRO_SOCKET_SOURCE",
            "VQRO_INSTALL_LOCKED",
        ] {
            assert!(!text
                .iter()
                .any(|x| x.starts_with(&format!("--setenv={name}"))));
        }
        assert_eq!(
            &text[text.len() - 3..],
            &["/private/a %n/bin/vqro", "serve", "$literal ; 'quoted' %u"]
        );
        assert!(!text.iter().any(|x| x.contains("secret-value")));
    }

    #[test]
    fn unsupported_service_arguments_fail_before_submission_instead_of_losing_bytes() {
        use std::os::unix::ffi::OsStringExt;
        let invalid = OsString::from_vec(vec![0xff]);
        let error = service_args(
            "test.service",
            &invalid,
            &[],
            None,
            Path::new("/private"),
            [],
        )
        .unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::InvalidInput);
    }
}
