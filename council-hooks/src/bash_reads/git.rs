//! Worktree paths named by Git read commands, using literal options and operands. Aliases, shell
//! expansions, environment overrides and Git config do not participate in this static classifier.

use std::path::{Component, Path, PathBuf};

struct Location {
    cwd: PathBuf,
    git_dir: Option<String>,
    work_tree: Option<String>,
}

pub(super) fn paths(args: &[String], project: &str, directory: &str) -> Vec<String> {
    let project = resolve(Path::new(project), ".");
    let Some((location, command, args)) = invocation(args, Path::new(directory)) else {
        return Vec::new();
    };
    if args
        .first()
        .is_some_and(|arg| arg == "-h" || arg == "--help")
    {
        return Vec::new();
    }
    let root = location.worktree(&project);
    let cwd = location.command_directory(&root);
    operands(command, args, cwd, &root)
        .into_iter()
        .filter(|path| path.starts_with(&project))
        .map(|path| crate::path_text::forward(&path.to_string_lossy()))
        .collect()
}

fn invocation<'a>(args: &'a [String], cwd: &Path) -> Option<(Location, &'a str, &'a [String])> {
    let mut location = Location {
        cwd: resolve(cwd, "."),
        git_dir: None,
        work_tree: None,
    };
    let mut remaining = args;
    while let Some((arg, rest)) = remaining.split_first() {
        if !arg.starts_with('-') {
            return Some((location, arg, rest));
        }
        let (option, attached) = arg
            .split_once('=')
            .map_or((arg.as_str(), None), |(key, value)| (key, Some(value)));
        let mut tail = rest;
        if takes_value(option) {
            let value = match attached {
                Some(value) => value,
                None => {
                    let (value, rest) = rest.split_first()?;
                    tail = rest;
                    value
                }
            };
            location.option(option, value)?;
        }
        remaining = tail;
    }
    None
}

fn takes_value(option: &str) -> bool {
    matches!(
        option,
        "-C" | "-c"
            | "--git-dir"
            | "--work-tree"
            | "--config-env"
            | "--namespace"
            | "--super-prefix"
            | "--attr-source"
    )
}

impl Location {
    fn option(&mut self, option: &str, value: &str) -> Option<()> {
        match option {
            "-C" if !value.is_empty() => self.cwd = literal_path(&self.cwd, value)?,
            "--git-dir" if is_literal(value) => self.git_dir = Some(value.to_owned()),
            "--work-tree" if is_literal(value) => self.work_tree = Some(value.to_owned()),
            "--git-dir" | "--work-tree" => return None,
            _ => {}
        }
        Some(())
    }

    fn worktree(&self, project: &Path) -> PathBuf {
        if let Some(tree) = &self.work_tree {
            return resolve(&self.cwd, tree);
        }
        if let Some(dir) = &self.git_dir {
            let dir = resolve(&self.cwd, dir);
            return match dir.file_name().and_then(|name| name.to_str()) {
                Some(".git") => dir.parent().unwrap_or(&dir).to_path_buf(),
                _ if dir.starts_with(project) => self.cwd.clone(),
                _ => dir,
            };
        }
        self.cwd
            .ancestors()
            .find(|dir| dir.join(".git").exists() || *dir == project)
            .unwrap_or(&self.cwd)
            .to_path_buf()
    }

    fn command_directory<'a>(&'a self, root: &'a Path) -> &'a Path {
        if self.work_tree.is_some() && !self.cwd.starts_with(root) {
            return root;
        }
        &self.cwd
    }
}

fn resolve(base: &Path, path: &str) -> PathBuf {
    let path = base.join(path);
    let mut resolved = PathBuf::new();
    for part in path.components() {
        match part {
            Component::CurDir => {}
            Component::ParentDir => {
                resolved.pop();
            }
            _ => resolved.push(part),
        }
    }
    resolved
}

fn literal_path(base: &Path, path: &str) -> Option<PathBuf> {
    is_literal(path).then(|| resolve(base, path))
}

fn is_literal(path: &str) -> bool {
    !path.is_empty() && !path.contains(['$', '`']) && !path.starts_with('~')
}

fn operands(command: &str, args: &[String], cwd: &Path, root: &Path) -> Vec<PathBuf> {
    let (options, paths) = split_paths(args);
    match command {
        "show" => object_paths(options, cwd, root),
        "cat-file" if flag(options, &["-p"]) => {
            let objects = object_paths(options, cwd, root);
            if objects.is_empty()
                && options
                    .iter()
                    .any(|arg| !arg.starts_with('-') && !arg.contains(':'))
            {
                return vec![root.to_path_buf()];
            }
            objects
        }
        "blame" | "annotate" => args
            .last()
            .filter(|path| !paths.is_empty() || !path.starts_with('-'))
            .and_then(|path| literal_path(cwd, path))
            .into_iter()
            .collect(),
        "grep" => grep_paths(options, paths, cwd),
        "log" => log_paths(options, paths, cwd, root),
        _ => Vec::new(),
    }
}

fn split_paths(args: &[String]) -> (&[String], &[String]) {
    args.iter()
        .position(|arg| arg == "--")
        .map_or((args, &[]), |index| (&args[..index], &args[index + 1..]))
}

fn flag(args: &[String], names: &[&str]) -> bool {
    args.iter().any(|arg| names.contains(&arg.as_str()))
}

fn object_paths(args: &[String], cwd: &Path, root: &Path) -> Vec<PathBuf> {
    args.iter()
        .filter(|arg| !arg.starts_with('-'))
        .filter_map(|arg| {
            let (revision, path) = arg.split_once(':')?;
            if path.is_empty() && !revision.is_empty() {
                return Some(root.to_path_buf());
            }
            let path = if revision.is_empty() {
                path.strip_prefix(['0', '1', '2', '3'])
                    .and_then(|rest| rest.strip_prefix(':'))
                    .unwrap_or(path)
            } else {
                path
            };
            if Path::new(path).has_root() {
                return None;
            }
            let base = if path.starts_with("./") || path.starts_with("../") {
                cwd
            } else {
                root
            };
            literal_path(base, path)
        })
        .collect()
}

fn grep_paths(options: &[String], paths: &[String], cwd: &Path) -> Vec<PathBuf> {
    if !paths.is_empty() {
        return paths
            .iter()
            .filter_map(|path| literal_path(cwd, path))
            .collect();
    }
    let names = grep_positionals(options);
    let found = existing_paths(&names, cwd);
    if found.is_empty() {
        return vec![cwd.to_path_buf()];
    }
    found
}

fn grep_positionals(args: &[String]) -> Vec<String> {
    let (mut skip, mut pattern) = (false, false);
    let mut names = Vec::new();
    for arg in args {
        if std::mem::take(&mut skip) {
            continue;
        }
        match arg.as_str() {
            "-e" | "-f" => {
                skip = true;
                pattern = true;
            }
            "-A" | "-B" | "-C" | "-m" | "--max-count" | "--max-depth" | "--threads" => skip = true,
            _ if arg.starts_with("-e") || arg.starts_with("-f") => pattern = true,
            _ if arg.starts_with('-') => {}
            _ if !pattern => pattern = true,
            _ => names.push(arg.clone()),
        }
    }
    names
}

fn existing_paths(args: &[String], cwd: &Path) -> Vec<PathBuf> {
    args.iter()
        .filter(|arg| !arg.starts_with('-'))
        .filter_map(|path| literal_path(cwd, path))
        .filter(|path| path.exists())
        .collect()
}

fn log_paths(options: &[String], paths: &[String], cwd: &Path, root: &Path) -> Vec<PathBuf> {
    let lines = options.iter().enumerate().filter_map(|(index, arg)| {
        let range = match arg.strip_prefix("-L")? {
            "" => options.get(index + 1)?.as_str(),
            attached => attached,
        };
        let (_, path) = range.trim_start_matches(':').split_once(':')?;
        literal_path(cwd, path)
    });
    let mut found: Vec<_> = lines.collect();
    if flag(options, &["-p", "--patch"]) {
        if paths.is_empty() {
            found.extend(existing_paths(options, cwd));
            if found.is_empty() {
                found.push(root.to_path_buf());
            }
        }
        found.extend(paths.iter().filter_map(|path| literal_path(cwd, path)));
    }
    found
}
