//! Commands, the changes the actuator holds and their log (ADRs 0061, 0062).
//! Every change is undone by its timer unless kept; what the actuator holds
//! is on disk, so a restart finds it and undoes what a crash left.

use std::collections::VecDeque;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use log::{info, warn};
use serde::{Deserialize, Serialize};

use crate::actions::{self, FileChange};
use crate::config::Config;
use crate::groups;

/// Log entries and handled ids kept for the agent to read back.
const KEEP: usize = 1000;

#[derive(Debug, Deserialize)]
#[serde(tag = "op", rename_all = "lowercase", deny_unknown_fields)]
pub enum Request {
    Apply {
        id: u64,
        action: String,
        groups: Vec<String>,
        #[serde(default)]
        value: Option<f64>,
        #[serde(default)]
        share: Option<f64>,
        revert_after_s: u64,
    },
    Revert {
        id: u64,
        reason: String,
    },
    Keep {
        id: u64,
    },
    /// Log entries numbered after `after`.
    Log {
        after: u64,
    },
}

#[derive(Debug, Serialize, Deserialize, PartialEq)]
pub struct Response {
    pub ok: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub entries: Option<Vec<Entry>>,
}

impl Response {
    fn ok() -> Self {
        Self { ok: true, error: None, entries: None }
    }

    fn refused(error: String) -> Self {
        Self { ok: false, error: Some(error), entries: None }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Event {
    Applied,
    Refused,
    Reverted,
    Kept,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Entry {
    pub seq: u64,
    pub id: u64,
    /// Milliseconds since the Unix epoch.
    pub at: i64,
    pub event: Event,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reason: Option<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub files: Vec<FileChange>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct Change {
    id: u64,
    action: String,
    files: Vec<FileChange>,
    applied_at: i64,
    /// When the timer undoes it; none once kept.
    deadline: Option<i64>,
    #[serde(default)]
    recovering: bool,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
struct State {
    boot_id: String,
    seq: u64,
    changes: Vec<Change>,
    log: VecDeque<Entry>,
    /// Ids already handled, so that a repeated command changes nothing.
    seen: VecDeque<u64>,
    #[serde(default)]
    highest_id: u64,
}

pub struct Actuator {
    root: PathBuf,
    protected: Vec<String>,
    max_revert_after_s: u64,
    path: PathBuf,
    state: State,
    dirty: bool,
}

impl Actuator {
    /// Loads what an earlier run held. After a reboot the groups are new and
    /// nothing is written; after a crash every change not kept is undone.
    pub fn open(config: &Config, state_dir: &Path, boot_id: &str) -> Result<Self, String> {
        let path = state_dir.join("state.json");
        let state = match std::fs::read(&path) {
            Ok(bytes) => serde_json::from_slice(&bytes).map_err(|e| format!("{}: {e}", path.display()))?,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => State::default(),
            Err(e) => return Err(format!("{}: {e}", path.display())),
        };
        let mut a = Actuator {
            root: config.cgroup_root.clone(),
            protected: config.protected_units.clone(),
            max_revert_after_s: config.max_revert_after_secs,
            path,
            state,
            dirty: true,
        };
        a.state.highest_id = a.state.highest_id.max(a.state.seen.iter().copied().max().unwrap_or(0));
        if a.state.boot_id != boot_id {
            for c in std::mem::take(&mut a.state.changes) {
                a.log(c.id, Event::Reverted, Some("the host rebooted".into()), Vec::new());
            }
            a.state.boot_id = boot_id.to_owned();
        } else {
            let left: Vec<u64> =
                a.state.changes.iter().filter(|c| c.deadline.is_some()).map(|c| c.id).collect();
            for id in left {
                a.revert(id, "the actuator restarted");
            }
        }
        a.save()?;
        Ok(a)
    }

    pub fn handle(&mut self, request: Request, now: i64) -> Response {
        if !matches!(request, Request::Log { .. }) {
            self.dirty = true;
        }
        let previous = self.state.clone();
        let keeping = matches!(request, Request::Keep { .. });
        let response = match request {
            Request::Apply { id, action, groups, value, share, revert_after_s } => {
                self.apply(id, &action, &groups, value, share, revert_after_s, now)
            }
            Request::Revert { id, reason } => {
                if !self.revert(id, &reason)
                    && !self.state.log.iter().any(|e| e.id == id && e.event == Event::Reverted)
                {
                    // Nothing held under this id: say so once, so the server stops asking.
                    self.log(id, Event::Reverted, Some("nothing held under this id".into()), Vec::new());
                    self.seen(id);
                }
                Response::ok()
            }
            Request::Keep { id } => match self.state.changes.iter_mut().find(|c| c.id == id) {
                Some(c) if !c.recovering => {
                    c.deadline = None;
                    info!("change {id} kept until its groups end or the host reboots");
                    self.log(id, Event::Kept, None, Vec::new());
                    Response::ok()
                }
                _ => Response::refused(format!("no retainable change {id} is held")),
            },
            Request::Log { after } => {
                if self.dirty
                    && let Err(err) = self.save()
                {
                    return Response::refused(format!("state is not durable: {err}"));
                }
                if after > 0 && self.state.log.front().is_some_and(|e| e.seq > after + 1) {
                    return Response::refused(
                        "actuator log gap; acknowledgement history was truncated".into(),
                    );
                }
                let entries = self.state.log.iter().filter(|e| e.seq > after).cloned().collect();
                return Response { ok: true, error: None, entries: Some(entries) };
            }
        };
        if let Err(err) = self.save() {
            if keeping {
                self.state = previous;
            }
            return Response::refused(format!("cannot save the state: {err}"));
        }
        response
    }

    #[allow(clippy::too_many_arguments)]
    fn apply(
        &mut self,
        id: u64,
        action: &str,
        names: &[String],
        value: Option<f64>,
        share: Option<f64>,
        revert_after_s: u64,
        now: i64,
    ) -> Response {
        if id <= self.state.highest_id || self.state.changes.iter().any(|c| c.id == id) {
            return Response::ok();
        }
        match self.plan(action, names, value, share, revert_after_s) {
            Err(reason) => {
                warn!("change {id} refused: {action} on {}: {reason}", names.join(", "));
                self.refuse(id, reason)
            }
            Ok(files) => {
                // Recovery intent must survive before the first cgroup write.
                let previous_highest = self.state.highest_id;
                self.state.highest_id = self.state.highest_id.max(id);
                self.state.changes.push(Change {
                    id,
                    action: action.to_owned(),
                    files: files.clone(),
                    applied_at: now,
                    deadline: Some(now + revert_after_s as i64 * 1000),
                    recovering: false,
                });
                if let Err(err) = self.save() {
                    self.state.changes.pop();
                    self.state.highest_id = previous_highest;
                    return self.refuse(id, format!("recovery intent could not be saved: {err}"));
                }
                self.seen(id);
                for f in &files {
                    if let Err(err) = actions::apply(&self.root, f) {
                        warn!("change {id}: application failed: {err}; recovery pending");
                        self.revert(id, &format!("application failed: {err}"));
                        // Do not report refusal while a partially applied change is held.
                        return Response::refused(err);
                    }
                    info!("change {id}: {action} {} {} {} -> {}", f.group, show(f), f.before, f.after);
                }
                self.log(id, Event::Applied, None, files);
                self.seen(id);
                Response::ok()
            }
        }
    }

    fn plan(
        &self,
        action: &str,
        names: &[String],
        value: Option<f64>,
        share: Option<f64>,
        revert_after_s: u64,
    ) -> Result<Vec<FileChange>, String> {
        let kind =
            actions::kind(action).ok_or_else(|| format!("'{action}' is not an action of the actuator"))?;
        if revert_after_s == 0 || revert_after_s > self.max_revert_after_s {
            return Err(format!("the timer must be 1..={} s", self.max_revert_after_s));
        }
        if names.is_empty() {
            return Err("no group of that name runs on the host".into());
        }
        if self.state.changes.len() >= 128 {
            return Err("too many retained changes; revert an earlier change first".into());
        }
        let mut files = Vec::new();
        for name in names {
            let dir = groups::target(&self.root, name, &self.protected)?;
            files.extend(actions::plan(kind, name, &dir, value, share)?);
        }
        if files.len() > 256 {
            return Err("an action may change at most 256 files".into());
        }
        for f in &files {
            if let Some(c) =
                self.state.changes.iter().find(|c| {
                    c.files.iter().any(|g| g.group == f.group && g.file == f.file && g.key == f.key)
                })
            {
                return Err(format!("{} {} is already changed by change {}", f.group, show(f), c.id));
            }
        }
        Ok(files)
    }

    fn refuse(&mut self, id: u64, reason: String) -> Response {
        self.log(id, Event::Refused, Some(reason.clone()), Vec::new());
        self.seen(id);
        Response::refused(reason)
    }

    /// Undoes a change held under `id`; false when none is.
    fn revert(&mut self, id: u64, reason: &str) -> bool {
        let Some(at) = self.state.changes.iter().position(|c| c.id == id) else { return false };
        self.state.changes[at].recovering = true;
        // Recovery retries even if the original change had been kept.
        self.state.changes[at].deadline = Some(0);
        if let Err(err) = self.save() {
            warn!("change {id}: cannot persist rollback intent: {err}");
            return true;
        }
        let mut pending = Vec::new();
        let mut left = 0;
        for f in self.state.changes[at].files.iter().rev() {
            match std::fs::metadata(self.root.join(&f.group)) {
                Err(err) if err.kind() == std::io::ErrorKind::NotFound => continue,
                Err(err) => {
                    warn!("change {id}: cannot inspect {}: {err}; will retry", f.group);
                    pending.push(f.clone());
                    continue;
                }
                Ok(_) => {}
            }
            match actions::holds(&self.root, f) {
                Ok(false) => {
                    left += 1;
                }
                Ok(true) => {
                    let restored = actions::revert(&self.root, f)
                        .and_then(|()| actions::matches(&self.root, f, &f.before))
                        .and_then(|ok| if ok { Ok(()) } else { Err("restoration readback differs".into()) });
                    if let Err(err) = restored {
                        warn!("change {id}: cannot restore {}: {err}; will retry", f.group);
                        pending.push(f.clone());
                    }
                }
                Err(err) => {
                    warn!("change {id}: cannot read {}: {err}; will retry", f.group);
                    pending.push(f.clone());
                }
            }
        }
        if !pending.is_empty() {
            self.state.changes[at].files = pending;
            return true;
        }
        self.state.changes.remove(at);
        let reason = if left == 0 {
            reason.to_owned()
        } else {
            format!(
                "{reason}; {left} file(s) changed externally or belonging to replacement groups were left alone"
            )
        };
        self.log(id, Event::Reverted, Some(reason), Vec::new());
        true
    }

    /// Runs the timers and forgets changes whose groups ended. Returns
    /// whether anything changed.
    pub fn tick(&mut self, now: i64) -> bool {
        let due: Vec<u64> = self
            .state
            .changes
            .iter()
            .filter(|c| c.deadline.is_some_and(|d| d <= now))
            .map(|c| c.id)
            .collect();
        let gone: Vec<u64> = self
            .state
            .changes
            .iter()
            .filter(|c| {
                c.files.iter().all(|f| {
                    std::fs::metadata(self.root.join(&f.group))
                        .is_err_and(|err| err.kind() == std::io::ErrorKind::NotFound)
                })
            })
            .map(|c| c.id)
            .collect();
        for &id in &due {
            self.revert(id, "the timer ran out");
            if let Some(c) = self.state.changes.iter_mut().find(|c| c.id == id) {
                c.deadline = Some(now + 1000);
            }
        }
        for &id in &gone {
            if let Some(at) = self.state.changes.iter().position(|c| c.id == id) {
                self.state.changes.remove(at);
                info!("change {id}: its groups ended");
                self.log(id, Event::Reverted, Some("its groups ended".into()), Vec::new());
            }
        }
        let changed = !due.is_empty() || !gone.is_empty();
        if changed {
            self.dirty = true;
        }
        if changed && let Err(err) = self.save() {
            warn!("cannot save the state: {err}");
        }
        changed
    }

    /// On a clean stop every change not kept is undone.
    pub fn stop(&mut self) {
        let left: Vec<u64> =
            self.state.changes.iter().filter(|c| c.deadline.is_some()).map(|c| c.id).collect();
        for id in left {
            self.revert(id, "the actuator stopped");
        }
        if let Err(err) = self.save() {
            warn!("cannot save the state: {err}");
        }
    }

    pub fn held(&self) -> usize {
        self.state.changes.len()
    }

    fn log(&mut self, id: u64, event: Event, reason: Option<String>, files: Vec<FileChange>) {
        let reason = reason.map(|mut text| {
            if text.len() > 2000 {
                let mut end = 2000;
                while !text.is_char_boundary(end) {
                    end -= 1;
                }
                text.truncate(end);
            }
            text
        });
        self.dirty = true;
        self.state.seq += 1;
        self.state.log.push_back(Entry { seq: self.state.seq, id, at: now_ms(), event, reason, files });
        while self.state.log.len() > KEEP {
            self.state.log.pop_front();
        }
    }

    fn seen(&mut self, id: u64) {
        self.state.highest_id = self.state.highest_id.max(id);
        if self.state.seen.contains(&id) {
            return;
        }
        self.state.seen.push_back(id);
        while self.state.seen.len() > KEEP {
            self.state.seen.pop_front();
        }
    }

    fn save(&mut self) -> Result<(), String> {
        let tmp = self.path.with_extension("json.tmp");
        let bytes = serde_json::to_vec(&self.state).map_err(|e| e.to_string())?;
        let persist = || -> std::io::Result<()> {
            let mut file = std::fs::File::create(&tmp)?;
            file.write_all(&bytes)?;
            file.sync_all()?;
            std::fs::rename(&tmp, &self.path)?;
            std::fs::File::open(self.path.parent().expect("state directory"))?.sync_all()
        };
        persist().map_err(|e| format!("{}: {e}", self.path.display()))?;
        self.dirty = false;
        Ok(())
    }
}

fn show(f: &FileChange) -> String {
    match &f.key {
        Some(key) => format!("{} {key}", f.file),
        None => f.file.clone(),
    }
}

pub fn now_ms() -> i64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_millis() as i64)
}

#[cfg(test)]
mod tests {
    use super::*;

    const GROUP: &str = "user.slice/app.slice/app-cp.scope";

    fn setup(name: &str) -> (Config, PathBuf) {
        let dir = std::env::temp_dir().join(format!("gungnir-actuator-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let group = dir.join("cgroup").join(GROUP);
        std::fs::create_dir_all(&group).unwrap();
        std::fs::create_dir_all(dir.join("state")).unwrap();
        std::fs::write(group.join("io.stat"), "259:0 rbytes=0 wbytes=800000000 rios=0 wios=900\n").unwrap();
        std::fs::write(group.join("io.max"), "").unwrap();
        std::fs::write(group.join("memory.current"), "2147483648\n").unwrap();
        std::fs::write(group.join("memory.high"), "max\n").unwrap();
        let config = Config {
            cgroup_root: dir.join("cgroup"),
            state_dir: Some(dir.join("state")),
            ..Config::default()
        };
        (config, dir)
    }

    fn apply(id: u64, action: &str, value: Option<f64>) -> Request {
        Request::Apply {
            id,
            action: action.into(),
            groups: vec![GROUP.into()],
            value,
            share: None,
            revert_after_s: 1800,
        }
    }

    fn io_max(dir: &Path) -> String {
        std::fs::read_to_string(dir.join("cgroup").join(GROUP).join("io.max")).unwrap()
    }

    fn events(a: &mut Actuator) -> Vec<(u64, Event)> {
        let log = a.handle(Request::Log { after: 0 }, 0).entries.unwrap();
        log.iter().map(|e| (e.id, e.event)).collect()
    }

    #[test]
    fn a_change_is_applied_once_and_undone_by_its_timer() {
        let (config, dir) = setup("timer");
        let mut a = Actuator::open(&config, &dir.join("state"), "boot-1").unwrap();
        assert!(a.handle(apply(7, "io_max_wbps", Some(40e6)), 1_000).ok);
        assert_eq!(io_max(&dir), "259:0 wbps=40000000");
        // The server repeats the command until it hears back: nothing more happens.
        assert!(a.handle(apply(7, "io_max_wbps", Some(10e6)), 2_000).ok);
        assert_eq!(io_max(&dir), "259:0 wbps=40000000");
        assert!(!a.tick(1_000 + 1_799_000));
        assert!(a.tick(1_000 + 1_800_000));
        assert_eq!(io_max(&dir), "259:0 wbps=max");
        assert_eq!(events(&mut a), vec![(7, Event::Applied), (7, Event::Reverted)]);
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn refusals_are_logged_and_nothing_is_written() {
        let (config, dir) = setup("refuse");
        let mut a = Actuator::open(&config, &dir.join("state"), "boot-1").unwrap();
        let r = a.handle(apply(1, "kill", None), 0);
        assert!(!r.ok && r.error.unwrap().contains("not an action"));
        let mut slice = apply(2, "io_max_wbps", Some(40e6));
        if let Request::Apply { groups, .. } = &mut slice {
            *groups = vec!["user.slice".into()];
        }
        assert!(!a.handle(slice, 0).ok);
        assert!(!a.handle(apply(3, "memory_high", Some(1e6)), 0).ok);
        assert_eq!(io_max(&dir), "");
        assert_eq!(a.held(), 0);
        assert_eq!(events(&mut a).iter().filter(|(_, e)| *e == Event::Refused).count(), 3);
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn a_kept_change_survives_a_restart_and_the_rest_is_undone() {
        let (config, dir) = setup("restart");
        let state = dir.join("state");
        {
            let mut a = Actuator::open(&config, &state, "boot-1").unwrap();
            assert!(a.handle(apply(1, "io_max_wbps", Some(40e6)), 0).ok);
            assert!(a.handle(apply(2, "memory_high", None).with_share(1.0), 0).ok);
            assert!(a.handle(Request::Keep { id: 2 }, 0).ok);
            // A crash: no stop.
        }
        let mut a = Actuator::open(&config, &state, "boot-1").unwrap();
        assert_eq!(io_max(&dir), "259:0 wbps=max");
        assert_eq!(a.held(), 1);
        a.stop();
        assert_eq!(a.held(), 1);
        let mut after_reboot = Actuator::open(&config, &state, "boot-2").unwrap();
        assert_eq!(after_reboot.held(), 0);
        let last = events(&mut after_reboot).pop().unwrap();
        assert_eq!(last, (2, Event::Reverted));
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn a_value_someone_else_changed_is_left_alone() {
        let (config, dir) = setup("other");
        let mut a = Actuator::open(&config, &dir.join("state"), "boot-1").unwrap();
        assert!(a.handle(apply(1, "io_max_wbps", Some(40e6)), 0).ok);
        std::fs::write(dir.join("cgroup").join(GROUP).join("io.max"), "259:0 wbps=5000000").unwrap();
        assert!(a.handle(Request::Revert { id: 1, reason: "operator".into() }, 0).ok);
        assert_eq!(io_max(&dir), "259:0 wbps=5000000");
        // An id the actuator never held is answered once, so the server stops asking.
        assert!(a.handle(Request::Revert { id: 9, reason: "operator".into() }, 0).ok);
        assert!(a.handle(Request::Revert { id: 9, reason: "operator".into() }, 0).ok);
        assert_eq!(events(&mut a).iter().filter(|(id, _)| *id == 9).count(), 1);
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn one_file_is_changed_by_one_change_at_a_time() {
        let (config, dir) = setup("twice");
        let mut a = Actuator::open(&config, &dir.join("state"), "boot-1").unwrap();
        assert!(a.handle(apply(1, "io_max_wbps", Some(40e6)), 0).ok);
        let r = a.handle(apply(2, "io_max_wbps", Some(20e6)), 0);
        assert!(r.error.unwrap().contains("already changed by change 1"));
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn failed_read_does_not_acknowledge_rollback_and_retries() {
        let (config, dir) = setup("rollback-read-failure");
        let mut a = Actuator::open(&config, &dir.join("state"), "boot-1").unwrap();
        assert!(a.handle(apply(1, "memory_high", Some(1.5e9)), 0).ok);
        let file = config.cgroup_root.join(GROUP).join("memory.high");
        let after = std::fs::read_to_string(&file).unwrap();
        std::fs::remove_file(&file).unwrap();
        std::fs::create_dir(&file).unwrap();
        a.handle(Request::Revert { id: 1, reason: "operator".into() }, 1);
        assert_eq!(a.held(), 1);
        assert!(!events(&mut a).iter().any(|(_, e)| *e == Event::Reverted));
        std::fs::remove_dir(&file).unwrap();
        std::fs::write(&file, after).unwrap();
        a.tick(2);
        assert_eq!(a.held(), 0);
        assert_eq!(std::fs::read_to_string(&file).unwrap(), "max");
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn failed_intent_persistence_prevents_any_cgroup_write() {
        let (config, dir) = setup("intent-failure");
        let mut a = Actuator::open(&config, &dir.join("state"), "boot-1").unwrap();
        std::fs::create_dir(dir.join("state/state.json.tmp")).unwrap();
        assert!(!a.handle(apply(1, "memory_high", Some(1.5e9)), 0).ok);
        assert_eq!(a.held(), 0);
        assert_eq!(
            std::fs::read_to_string(config.cgroup_root.join(GROUP).join("memory.high")).unwrap(),
            "max\n"
        );
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn replacement_group_is_never_restored_with_an_old_value() {
        let (config, dir) = setup("replacement");
        let mut a = Actuator::open(&config, &dir.join("state"), "boot-1").unwrap();
        assert!(a.handle(apply(1, "memory_high", Some(1.5e9)), 0).ok);
        let group = config.cgroup_root.join(GROUP);
        let after = std::fs::read_to_string(group.join("memory.high")).unwrap();
        std::fs::rename(&group, dir.join("old-group")).unwrap();
        std::fs::create_dir(&group).unwrap();
        std::fs::write(group.join("memory.high"), &after).unwrap();
        a.handle(Request::Revert { id: 1, reason: "operator".into() }, 1);
        assert_eq!(a.held(), 0);
        assert_eq!(std::fs::read_to_string(group.join("memory.high")).unwrap(), after);
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn inaccessible_group_metadata_is_not_a_vanished_group() {
        let (config, dir) = setup("metadata-failure");
        let mut a = Actuator::open(&config, &dir.join("state"), "boot-1").unwrap();
        assert!(a.handle(apply(1, "memory_high", Some(1.5e9)), 0).ok);
        let group = config.cgroup_root.join(GROUP);
        let original = dir.join("original-group");
        std::fs::rename(&group, &original).unwrap();
        std::os::unix::fs::symlink(&group, &group).unwrap();
        a.tick(1);
        assert_eq!(a.held(), 1);
        a.handle(Request::Revert { id: 1, reason: "operator".into() }, 1);
        assert_eq!(a.held(), 1);
        assert!(!events(&mut a).iter().any(|(_, e)| *e == Event::Reverted));
        std::fs::remove_file(&group).unwrap();
        std::fs::rename(&original, &group).unwrap();
        a.tick(2);
        assert_eq!(a.held(), 0);
        assert_eq!(std::fs::read_to_string(group.join("memory.high")).unwrap(), "max");
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn failed_keep_persistence_never_acknowledges_keep_or_disables_the_timer() {
        let (config, dir) = setup("keep-persistence-failure");
        let mut a = Actuator::open(&config, &dir.join("state"), "boot-1").unwrap();
        assert!(a.handle(apply(1, "memory_high", Some(1.5e9)), 0).ok);
        let tmp = dir.join("state/state.json.tmp");
        std::fs::create_dir(&tmp).unwrap();
        assert!(!a.handle(Request::Keep { id: 1 }, 1).ok);
        assert!(!a.handle(Request::Log { after: 0 }, 1).ok);
        std::fs::remove_dir(&tmp).unwrap();
        assert!(!events(&mut a).iter().any(|(_, e)| *e == Event::Kept));
        a.tick(1_800_001);
        assert_eq!(a.held(), 0);
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn cancellation_before_apply_tombstones_the_id() {
        let (config, dir) = setup("cancel-before-apply");
        let mut a = Actuator::open(&config, &dir.join("state"), "boot-1").unwrap();
        assert!(a.handle(Request::Revert { id: 1, reason: "cancel".into() }, 0).ok);
        assert!(a.handle(apply(1, "memory_high", Some(1.5e9)), 1).ok);
        assert_eq!(a.held(), 0);
        std::fs::remove_dir_all(dir).unwrap();
    }

    impl Request {
        fn with_share(mut self, s: f64) -> Self {
            if let Request::Apply { share, .. } = &mut self {
                *share = Some(s);
            }
            self
        }
    }
}
