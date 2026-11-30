//! Commands and acknowledgements travel independently of telemetry and its spool.
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::Duration;

use crate::{actuation::Actuation, config::Config, transport::Transport};

pub fn start(config: &Config, token: &str, stop: Arc<AtomicBool>) -> Vec<JoinHandle<()>> {
    let actuation = Arc::new(Mutex::new(Actuation::new(
        (!config.actuator_socket.as_os_str().is_empty()).then(|| config.actuator_socket.clone()),
        config.cgroup_root.clone(),
    )));
    let commands = Transport::new(&config.server_url, token, Duration::from_secs(30));
    let results = Transport::new(&config.server_url, token, Duration::from_secs(3));
    let command_stop = Arc::clone(&stop);
    let command_actuation = Arc::clone(&actuation);
    let command_thread = thread::spawn(move || {
        let mut backoff = 1;
        while !command_stop.load(Ordering::Relaxed) {
            match commands.commands() {
                Ok(commands) => {
                    let empty = commands.is_empty();
                    command_actuation.lock().expect("actuation").run(commands);
                    backoff = 1;
                    // Bound retries when a command still awaits its acknowledgement.
                    if !empty {
                        thread::sleep(Duration::from_millis(250));
                    }
                }
                Err(_) => {
                    for _ in 0..backoff * 4 {
                        if command_stop.load(Ordering::Relaxed) {
                            break;
                        }
                        thread::sleep(Duration::from_millis(250));
                    }
                    backoff = (backoff * 2).min(30);
                }
            }
        }
    });
    let result_thread = thread::spawn(move || {
        while !stop.load(Ordering::Relaxed) {
            let entries = actuation.lock().expect("actuation").pending();
            if !entries.is_empty() && results.results(&entries).is_ok() {
                actuation.lock().expect("actuation").delivered(&entries);
            }
            thread::sleep(Duration::from_millis(500));
        }
    });
    vec![command_thread, result_thread]
}
