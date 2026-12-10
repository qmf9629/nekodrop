// SPDX-License-Identifier: GPL-2.0-only
// Session/token encryption is backed by the desktop Secret Service. No fallback
// key or password is written alongside the encrypted credentials.
use std::io::{Read, Write};
use std::path::Path;
use std::process::{Command, Stdio};

fn crypt(path: &Path, data: &[u8], protect: bool) -> Result<Vec<u8>, String> {
    let helper = std::env::current_exe().map_err(|e| e.to_string())?.with_file_name("secret_service.py");
    let python = std::env::var_os("NEKODROP_PYTHON").unwrap_or_else(|| "python3".into());
    let mut process = Command::new(python).arg(helper)
        .arg(if protect { "encrypt" } else { "decrypt" }).arg(path)
        .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped())
        .spawn().map_err(|e| format!("Secret Service helper: {e}"))?;
    let mut input = process.stdin.take().ok_or("Secret Service helper has no input")?;
    input.write_all(data).map_err(|e| e.to_string())?;
    drop(input);
    let mut output = Vec::new();
    process.stdout.take().ok_or("Secret Service helper has no output")?
        .take(4 * 1024 * 1024 + 1).read_to_end(&mut output).map_err(|e| e.to_string())?;
    let status = process.wait().map_err(|e| e.to_string())?;
    if !status.success() || output.len() > 4 * 1024 * 1024 {
        return Err("Desktop Secret Service could not protect credentials; unlock the login keyring and retry".into());
    }
    Ok(output)
}

pub fn write(path: &Path, data: &[u8]) -> Result<(), String> {
    let bytes = crypt(path, data, true)?;
    let temporary = path.with_extension("encrypted.new");
    std::fs::write(&temporary, bytes).and_then(|()| std::fs::rename(&temporary, path)).map_err(|e| e.to_string())
}

pub fn read(path: &Path) -> Result<Vec<u8>, String> {
    crypt(path, &std::fs::read(path).map_err(|e| e.to_string())?, false)
}
