//! Native stdio relay for installed Stackemic MCP servers.

mod bridge;
mod http;
mod jsonrpc;
mod resolve;
mod saved;
mod sse;

use std::path::{Path, PathBuf};
use std::process::ExitCode;

const DEFAULT_RESOLVER_MODULE: &str = "stackemic.adapters.fastmcp.resolve";

#[derive(Debug, PartialEq)]
pub struct Options {
    pub app: String,
    pub server: Option<String>,
    pub python: PathBuf,
    pub launcher: Option<PathBuf>,
    pub resolver_module: String,
}

#[derive(Debug, PartialEq)]
pub enum Parsed {
    Run(Options),
    Version,
}

#[derive(Debug, PartialEq)]
pub struct Exit {
    pub code: u8,
    pub message: String,
}

fn usage(message: String) -> Exit {
    Exit { code: 2, message }
}

pub fn parse_options(
    args: impl Iterator<Item = String>,
    current_exe: &Path,
) -> Result<Parsed, Exit> {
    let mut app = None;
    let mut server = None;
    let mut python = None;
    let mut launcher = None;
    let mut resolver_module = None;
    let mut args = args;
    while let Some(arg) = args.next() {
        let mut value = |name: &str| {
            args.next()
                .ok_or_else(|| usage(format!("Error: {name} needs a value.")))
        };
        match arg.as_str() {
            "--version" => return Ok(Parsed::Version),
            "--app" => app = Some(value("--app")?),
            "--server" => server = Some(value("--server")?),
            "--python" => python = Some(PathBuf::from(value("--python")?)),
            "--launcher" => launcher = Some(PathBuf::from(value("--launcher")?)),
            "--resolver-module" => resolver_module = Some(value("--resolver-module")?),
            other => return Err(usage(format!("Error: unknown argument '{other}'."))),
        }
    }
    let app = app.ok_or_else(|| usage("Error: --app is required.".to_string()))?;
    let python = python.unwrap_or_else(|| {
        let name = if cfg!(windows) {
            "python.exe"
        } else {
            "python"
        };
        current_exe
            .parent()
            .unwrap_or_else(|| Path::new(""))
            .join(name)
    });
    Ok(Parsed::Run(Options {
        app,
        server,
        python,
        launcher,
        resolver_module: resolver_module.unwrap_or_else(|| DEFAULT_RESOLVER_MODULE.to_string()),
    }))
}

fn fail(message: &str, code: u8) -> ExitCode {
    eprintln!("{message}");
    ExitCode::from(code)
}

fn main() -> ExitCode {
    let current_exe = std::env::current_exe().unwrap_or_default();
    let options = match parse_options(std::env::args().skip(1), &current_exe) {
        Ok(Parsed::Run(options)) => options,
        Ok(Parsed::Version) => {
            println!("stackemic-fastmcp {}", env!("CARGO_PKG_VERSION"));
            return ExitCode::SUCCESS;
        }
        Err(exit) => return fail(&exit.message, exit.code),
    };
    if !options.python.is_file() {
        return fail(
            "Error: stackemic-fastmcp could not find the Python interpreter of its environment; pass --python.",
            1,
        );
    }
    let http = http::Http::new();
    let location = saved::location(&options);
    let resolution = match location
        .as_deref()
        .and_then(|path| saved::load(path, &http))
    {
        Some(resolution) => resolution,
        None => match resolve::initial(&options, location.as_deref()) {
            Ok(resolution) => resolution,
            Err(message) => return fail(&format!("Error: {message}"), 1),
        },
    };
    std::process::exit(bridge::Bridge::new(options, http, resolution).run())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parse(args: &[&str]) -> Result<Parsed, Exit> {
        parse_options(
            args.iter().map(|arg| arg.to_string()),
            Path::new("/env/bin/stackemic-fastmcp"),
        )
    }

    #[test]
    fn requires_app() {
        let exit = parse(&["--server", "users"]).unwrap_err();
        assert_eq!(exit.code, 2);
        assert_eq!(exit.message, "Error: --app is required.");
    }

    #[test]
    fn rejects_unknown_arguments() {
        let exit = parse(&["--app", "a", "--bogus"]).unwrap_err();
        assert_eq!(exit.code, 2);
        assert_eq!(exit.message, "Error: unknown argument '--bogus'.");
    }

    #[test]
    fn defaults_python_next_to_the_executable() {
        let Parsed::Run(options) = parse(&["--app", "a"]).unwrap() else {
            panic!("expected options");
        };
        let name = if cfg!(windows) {
            "python.exe"
        } else {
            "python"
        };
        assert_eq!(options.python, Path::new("/env/bin").join(name));
        assert_eq!(options.resolver_module, DEFAULT_RESOLVER_MODULE);
        assert_eq!(options.server, None);
    }

    #[test]
    fn reads_every_option() {
        let Parsed::Run(options) = parse(&[
            "--app",
            "a",
            "--server",
            "s",
            "--python",
            "/p",
            "--launcher",
            "/bin/a-mcp",
            "--resolver-module",
            "m",
        ])
        .unwrap() else {
            panic!("expected options");
        };
        assert_eq!(options.server.as_deref(), Some("s"));
        assert_eq!(options.python, PathBuf::from("/p"));
        assert_eq!(options.launcher, Some(PathBuf::from("/bin/a-mcp")));
        assert_eq!(options.resolver_module, "m");
    }

    #[test]
    fn prints_version() {
        assert_eq!(parse(&["--version"]).unwrap(), Parsed::Version);
    }
}
