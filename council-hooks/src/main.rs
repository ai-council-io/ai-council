fn main() {
    let env = council_hooks::env::Env::from_process();
    let args: Vec<String> = std::env::args().skip(1).collect();
    std::process::exit(council_hooks::cli::run(&env, &args));
}
