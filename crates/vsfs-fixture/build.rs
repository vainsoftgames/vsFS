use std::{env, path::PathBuf, process::Command};

fn main() {
    winfsp::build::winfsp_link_delayload();
    println!("cargo:rerun-if-changed=../../assets/vsFS.ico");
    println!("cargo:rerun-if-changed=vsfs.rc");
    println!("cargo:rerun-if-env-changed=RC");
    if env::var("CARGO_CFG_TARGET_ENV").as_deref() != Ok("msvc") {
        return;
    }
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap()).join("vsfs.res");
    let rc = env::var_os("RC").map(PathBuf::from).or_else(|| {
        let kits = PathBuf::from(env::var_os("ProgramFiles(x86)")?).join("Windows Kits/10/bin");
        kits.read_dir().ok()?.flatten().map(|v| v.path().join("x64/rc.exe"))
            .filter(|path| path.is_file()).max()
    }).unwrap_or_else(|| "rc.exe".into());
    let version = env::var("CARGO_PKG_VERSION").unwrap();
    let status = Command::new(rc).args(["/nologo", "/d"])
        .arg(format!("VSFS_NUMBERS={},0", version.replace('.', ",")))
        .arg("/d").arg(format!("VSFS_VERSION=\"{version}\""))
        .arg("/fo").arg(&out)
        .arg("vsfs.rc").status().expect("Set RC to the Windows SDK rc.exe path");
    assert!(status.success(), "Failed to compile vsFS Windows icon");
    println!("cargo:rustc-link-arg-bins={}",out.display());
}
