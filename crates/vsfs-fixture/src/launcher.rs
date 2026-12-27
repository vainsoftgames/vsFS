#![windows_subsystem = "windows"]

use std::{env, io, path::PathBuf, process::Command};

fn launch() -> io::Result<()> {
    let exe = env::current_exe()?;
    let folder = exe.parent().unwrap();
    let root = if folder.join("vsfs_gui.py").is_file() {
        folder
    } else {
        // Also support running from target/bonjour/release.
        folder.ancestors().nth(3).filter(|dir| dir.join("target/bonjour/release")==folder)
            .ok_or_else(|| io::Error::other("Place vsFS.exe beside vsfs_gui.py"))?
    };
    let script = root.join("vsfs_gui.py");
    if !script.is_file() {return Err(io::Error::other("Missing vsfs_gui.py"))}
    let bundled = PathBuf::from(env::var_os("USERPROFILE").unwrap_or_default())
        .join(".cache/codex-runtimes/codex-primary-runtime/dependencies/python/pythonw.exe");
    let python = env::var_os("VSFS_PYTHON").map(PathBuf::from)
        .unwrap_or_else(|| if bundled.is_file() {bundled} else {"pythonw.exe".into()});
    let mut command = Command::new(python);
    command.current_dir(root).arg(script);
    let args: Vec<_> = env::args_os().skip(1).collect();
    if !args.is_empty() {
        if args.len() != 2 || args[0] != "--link" ||
            !args[1].to_string_lossy().get(..7).is_some_and(|s| s.eq_ignore_ascii_case("vsfs://")) {
            return Err(io::Error::other("Expected one vsFS link"));
        }
        command.args(args);
    }
    command.spawn()?;
    Ok(())
}

fn main() {
    if let Err(error)=launch() {
        #[link(name="user32")]
        unsafe extern "system" {
            fn MessageBoxW(hwnd:usize, text:*const u16, title:*const u16, flags:u32)->i32;
        }
        let msg:Vec<_>=format!("Cannot start vsFS. {error}\nCheck Python with Tk and VSFS_PYTHON.")
            .encode_utf16().chain(Some(0)).collect();
        let title:Vec<_>="vsFS".encode_utf16().chain(Some(0)).collect();
        unsafe{MessageBoxW(0,msg.as_ptr(),title.as_ptr(),16);}
        std::process::exit(1);
    }
}
