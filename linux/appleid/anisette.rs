// SPDX-License-Identifier: GPL-2.0-only
// Linux lifecycle around the unchanged WirDrop ADI protocol and Apple HTTPS calls.
use std::io::{BufRead, BufReader, Write};
use std::path::Path;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc::{Receiver, RecvTimeoutError};
use std::time::Duration;
use plist::{Dictionary, Value};

const LOOKUP: &str = "https://gsa.apple.com/grandslam/GsService2/lookup";
const ANSWER_WITHIN: Duration = Duration::from_secs(60);

pub struct Anisette {
    helper: Child,
    input: ChildStdin,
    answers: Receiver<String>,
    device: String,
    local_user: String,
    locale: String,
}

impl Drop for Anisette {
    fn drop(&mut self) {
        let _ = self.helper.kill();
        let _ = self.helper.wait();
    }
}

impl Anisette {
    pub async fn start(out: &Path) -> Result<Anisette, String> {
        say!("starting local Apple anisette");
        let state = out.join("anisette");
        std::fs::create_dir_all(&state).map_err(|e| e.to_string())?;
        let libraries = std::env::var_os("NEKODROP_ANISETTE_LIBRARIES")
            .ok_or("Prepare the local Apple ADI components before signing in")?;
        let identity = state.join("device.txt");
        let pair = std::fs::read_to_string(&identity).unwrap_or_default();
        let fields: Vec<_> = pair.split_whitespace().collect();
        let (device, local_user) = if fields.len() == 2 && fields[0].len() == 36 && fields[1].len() == 64 {
            (fields[0].to_string(), fields[1].to_string())
        } else {
            let hex = |bytes: &[u8]| bytes.iter().map(|b| format!("{b:02X}")).collect::<String>();
            let id = hex(&rand::random::<[u8; 16]>());
            let device = format!("{}-{}-{}-{}-{}", &id[..8], &id[8..12], &id[12..16], &id[16..20], &id[20..]);
            let local_user = hex(&rand::random::<[u8; 32]>());
            std::fs::write(&identity, format!("{device} {local_user}\n")).map_err(|e| e.to_string())?;
            (device, local_user)
        };
        let exe = std::env::current_exe().map_err(|e| e.to_string())?.with_file_name("anisette-linux");
        let mut helper = Command::new(&exe).arg("--libraries").arg(libraries)
            .arg("--data").arg(&state).arg("--identifier").arg(&device[..16])
            .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null())
            .spawn().map_err(|e| format!("{}: {e}", exe.display()))?;
        let input = helper.stdin.take().ok_or("the local ADI helper has no input")?;
        let output = BufReader::new(helper.stdout.take().ok_or("the local ADI helper has no output")?);
        let (send, answers) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            for line in output.lines().map_while(Result::ok) {
                if send.send(line).is_err() { break; }
            }
        });
        let locale = std::env::var("LANG").unwrap_or_else(|_| "en_US".into());
        let locale = locale.split('.').next().unwrap_or("en_US").to_string();
        let mut anisette = Anisette { helper, input, answers, device, local_user, locale };
        if anisette.otp().is_err() {
            say!("registering this computer with Apple");
            anisette.provision().await?;
            anisette.otp()?;
        }
        Ok(anisette)
    }

    /* SHARED_METHODS */
}

fn text(dictionary: &Dictionary, key: &str) -> Result<String, String> {
    dictionary.get(key).and_then(Value::as_string).map(str::to_string)
        .ok_or(format!("Apple's answer has no {key}"))
}

fn time_zone() -> String { "UTC".to_string() }

/* SHARED_CLOCK */
