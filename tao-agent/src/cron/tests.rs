use super::*;
use serde_json::json;

fn tmp(tag: &str) -> PathBuf {
    std::env::temp_dir().join(format!(
        "tao-cron-{}-{}-{}.json",
        std::process::id(),
        now_ms(),
        tag
    ))
}
fn list(s: &Scheduler) -> String {
    cron_list(&Value::Null, s).unwrap()
}
fn due(s: &Scheduler) -> u64 {
    s.table.borrow().as_ref().unwrap().jobs[0].due_ms
}

#[test]
fn tools_create_trigger_delete() {
    let s = Scheduler::new();
    assert!(
        cron_create(&json!({"type":"once","delay_ms":60,"message":"提醒"}), &s)
            .unwrap()
            .contains("id=1")
    );
    assert!(cron_create(
        &json!({"type":"interval","interval_ms":500,"message":"报时"}),
        &s
    )
    .unwrap()
    .contains("id=2"));
    assert!(list(&s).contains("2 个定时任务"));
    let t = due(&s);
    assert!(s.claim(t - 1).unwrap().is_none());
    let ev = s.claim(t).unwrap().unwrap();
    assert_eq!(event_as_message(&ev), "[定时器触发 id=1] 提醒");
    assert!(s.claim(t).unwrap().is_none());
    s.settle(1, true, t).unwrap();
    assert!(list(&s).contains("1 个定时任务"));
    assert!(cron_delete(&json!({"id":2}), &s)
        .unwrap()
        .contains("已删除"));
    assert!(cron_delete(&json!({"id":2}), &s).is_err());
    assert!(list(&s).contains("没有定时任务"));
}

#[test]
fn reject_invalid_timer() {
    let s = Scheduler::new();
    for arg in [
        json!({"type":"other","message":"x"}),
        json!({"type":"interval","interval_ms":99,"message":"x"}),
        json!({"type":"once","delay_ms":u64::MAX,"message":"x"}),
    ] {
        assert!(cron_create(&arg, &s).is_err());
    }
}

#[test]
fn restart_preserves_deadline_and_delivers_overdue_once() {
    let f = tmp("restart");
    let open = || Scheduler::with_persist(&f, Some("A"));
    let s = open();
    let id = s.create("once", 60000, "未领").unwrap();
    let t = due(&s);
    drop(s);
    for _ in 0..3 {
        let s = open();
        assert_eq!(due(&s), t);
        assert!(s.claim(t - 1).unwrap().is_none());
    }
    let s = open();
    assert_eq!(s.due_preview(t + 10).len(), 1);
    assert_eq!(s.claim(t + 10).unwrap().unwrap().job_id, id);
    s.settle(id, true, t + 20).unwrap();
    drop(s);
    let s = open();
    assert!(s.claim(t + 30).unwrap().is_none());
    assert!(s.create("once", 0, "新任务").unwrap() > id);
}

#[test]
fn crash_and_error_require_review_not_replay() {
    let f = tmp("crash");
    let open = || Scheduler::with_persist(&f, None);
    let s = open();
    s.create("once", 0, "中途崩溃").unwrap();
    s.create("interval", 100, "断供").unwrap();
    let t = now_ms() + 1000;
    assert_eq!(s.claim(t).unwrap().unwrap().job_id, 1);
    drop(s);
    let s = open();
    assert_eq!(s.claim(t).unwrap().unwrap().job_id, 2);
    s.settle(2, false, t).unwrap();
    drop(s);
    let s = open();
    assert_eq!(list(&s).matches("暂停待核对").count(), 2);
    assert!(s.claim(t + 1000).unwrap().is_none());
}

#[test]
fn intervals_coalesce_and_keep_phase() {
    let s = Scheduler::new();
    let id = s.create("interval", 100, "周期").unwrap();
    let t = due(&s);
    for offset in [0, 100, 100000] {
        let ev = s.claim(t + offset).unwrap().unwrap();
        assert_eq!(ev.job_id, id);
        s.settle(id, true, t + offset + 70).unwrap();
        assert!(s.claim(t + offset + 99).unwrap().is_none());
        assert_eq!(due(&s), t + offset + 100);
    }
    s.claim(t + 100100).unwrap().unwrap();
    cron_delete(&json!({"id":id}), &s).unwrap();
    s.settle(id, true, t + 100110).unwrap();
    assert!(s.claim(t + 200000).unwrap().is_none());
}

#[test]
fn seat_lock_and_owner_are_both_required() {
    let base = tmp("base");
    let a = default_path(&base, Some("a/b"));
    let b = default_path(&base, Some("a_b"));
    assert_ne!(a, b);
    assert_eq!(default_path(&base, None), base);
    let f = tmp("lock");
    let s = Scheduler::with_persist(&f, Some("a"));
    s.create("once", 0, "A").unwrap();
    assert!(Scheduler::with_persist(&f, Some("a"))
        .create("once", 0, "不能覆盖")
        .is_err());
    drop(s);
    let other = Scheduler::with_persist(&f, Some("b"));
    assert!(other.claim(now_ms()).unwrap().is_none());
    assert!(cron_list(&Value::Null, &other).is_err());
    assert_eq!(
        Scheduler::with_persist(&f, Some("a"))
            .claim(now_ms())
            .unwrap()
            .unwrap()
            .message,
        "A"
    );
}

#[test]
fn v1_expired_once_is_ambiguous() {
    let f = tmp("old");
    let data = json!({"version":1,"jobs":[{"id":7,"kind":"once","ms":100,"message":"旧提醒","created_at_ms":1},{"id":9,"kind":"interval","ms":100,"message":"旧周期","created_at_ms":1}]});
    fs::write(&f, data.to_string()).unwrap();
    let s = Scheduler::with_persist(&f, None);
    assert!(list(&s).contains("暂停待核对"));
    assert_eq!(s.claim(now_ms()).unwrap().unwrap().job_id, 9);
    assert_eq!(s.create("once", 60000, "新任务").unwrap(), 10);
}

#[test]
fn bad_data_and_write_errors_cannot_acknowledge_or_overwrite() {
    let f = tmp("bad");
    for raw in ["不是json", r#"{"version":2,"jobs":[]}"#] {
        fs::write(&f, raw).unwrap();
        let s = Scheduler::with_persist(&f, None);
        assert!(s.create("once", 0, "x").is_err());
        assert_eq!(fs::read_to_string(&f).unwrap(), raw);
    }
    let f = tmp("fail");
    let s = Scheduler::with_persist(&f, None);
    s.create("once", 0, "任务").unwrap();
    fs::create_dir(f.with_added_extension("tmp")).unwrap();
    assert!(s.claim(now_ms()).is_err());
    assert!(cron_list(&Value::Null, &s).is_err());
    let data: Value = serde_json::from_slice(&fs::read(f).unwrap()).unwrap();
    assert_eq!(data["jobs"][0]["state"], "ready");
}
