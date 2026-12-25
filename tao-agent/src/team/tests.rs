use super::*;
use serde_json::{json, Value};
use std::fs;
const CAP: &str = "cap1:cap1";
const OTHER: &str = "cap2:cap1";
const WORKER: &str = "cap1:footman1";
const BASIS: &str = "--goal 修复队列 --tradeoff 仅改投递端 --page notes/queue.md";
const DIRECT: &str = "--from cap1:cap1 --title 核对原单 --reason 仅需核对本席输出 --complexity simple";
const RECEIPT: &str = "--evidence 本地3例通过 --deviation 无 --suggestion 无";
const SUMMARY: &str = "--judgment 原判断符合现场 --action 核对三个队列样本";

fn setup(name: &str) -> std::path::PathBuf {
    let dir = std::env::temp_dir().join(format!("team-{name}-{}-{}",std::process::id(),dispatch::now_ms()));
    fs::create_dir(&dir).unwrap();
    let mut doc = seats::default_doc();
    let mut reviewer = seats::binding_for(&doc,CAP).unwrap().clone();
    reviewer.seat = OTHER.into();
    reviewer.person = "reviewer".into();
    doc.bindings.push(reviewer);
    seats::save(&dir.join("seats.json"), &doc).unwrap();
    fs::create_dir_all(dir.join("wiki/notes")).unwrap();
    fs::write(dir.join("wiki/notes/queue.md"), "# 队列\n断点核对原单，避免重复投递。\n").unwrap();
    dir.join("dispatch.json")
}

fn call(path: &Path, args: &str) -> i32 {
    let mut argv: Vec<_> = args.split_whitespace().map(str::to_string).collect();
    argv.extend(["--dispatch-file".into(),path.display().to_string(),
        "--seats-file".into(),path.with_file_name("seats.json").display().to_string()]);
    if !argv.iter().any(|a| a == "--wiki-dir") {
        argv.extend(["--wiki-dir".into(),path.with_file_name("wiki").display().to_string()]);
    }
    dispatch::cli_main(&argv)
}

fn entry(file: &Path, id: &str) -> Value {
    serde_json::from_str(&command(file, &Flags::new(), &["show".into(), id.into()]).unwrap()).unwrap()
}

fn direct_approved(file: &Path, id: &str) {
    assert_eq!(call(file, &format!("direct {id} {DIRECT} {BASIS}")), 0);
    assert_eq!(call(file, &format!("submit {id} --from {CAP} --round 1 --note 实测完成 {RECEIPT}")), 0);
    assert_eq!(call(file, &format!("approve {id} --from {CAP} --round 1 --note 自检三例通过")), 0);
    let e = entry(file, id);
    assert_eq!(e["state"], "optimize");
    assert_eq!(e["team"]["loop"]["review"]["self_check"], true);
}

#[test]
fn review_and_return_are_distinct_from_submission() {
    let file=setup("loop");
    let run=|s: &str|call(&file,s);
    assert_ne!(run(&format!("assign A --from cap1:cap1 --to cap2:footman1 --title x {BASIS}")),0);
    assert_eq!(run(&format!("assign A --from cap1:cap1 --to cap1:footman1 --title add {BASIS}")),0);
    assert!(take(&file,"cap2:footman1").unwrap().is_none());
    assert_ne!(run(&format!("submit A --from cap1:footman1 --round 1 --note early {RECEIPT}")),0);
    assert!(take(&file,WORKER).unwrap().unwrap().0);
    assert!(take(&file,WORKER).unwrap().is_none());
    assert_ne!(run("submit A --from cap1:footman1 --round 1 --note 无证据"),0);
    assert_eq!(run("block A --from cap1:footman1 --round 1 --note missing --evidence 打开失败ENOENT --deviation 缺文件 --suggestion 补清单"),0);
    assert!(take(&file,CAP).unwrap().unwrap().1.contains("missing"));
    assert_ne!(run("approve A --from cap1:cap1 --round 1 --note wrong"),0);
    assert_eq!(run("return A --from cap1:cap1 --round 1 --note retry"),0);
    let e = entry(&file,"A");
    assert_eq!(e["team"]["loop"]["history"][0]["act"]["evidence"], "打开失败ENOENT");
    assert!(e["team"]["loop"]["act"].is_null());
    let (fresh,text)=take(&file,WORKER).unwrap().unwrap();
    assert!(!fresh && text.contains("retry"));
    assert_ne!(run(&format!("submit A --from cap1:footman1 --round 1 --note stale {RECEIPT}")),0);
    assert_eq!(run(&format!("submit A --from cap1:footman1 --round 2 --note done {RECEIPT}")),0);
    assert!(take(&file,CAP).unwrap().unwrap().1.contains(WORKER));
    assert_ne!(run("close A"),0);
    assert_ne!(run("requeue A"),0);
    assert_ne!(run("approve A --from cap1:footman1 --round 2 --note self"),0);
    assert_ne!(run(&format!("assign B --from cap1:cap1 --to cap1:footman1 --title tooearly {BASIS}")),0);
    assert_eq!(run("approve A --from cap1:cap1 --round 2 --note checked"),0);
    assert_eq!(entry(&file,"A")["state"], "optimize");
    assert!(!dispatch::has_open_dispatch_for(&file,WORKER));
    assert!(command(&file,&Flags::new(), &["overview".into()]).unwrap().contains("[optimize]"));
    assert_eq!(run(&format!("assign B --from cap1:cap1 --to cap1:footman1 --title next {BASIS}")),0);
    let f = |seat: &str, round| run(&format!("optimize A --from {seat} --round {round} {SUMMARY} --kind reuse --note 原页仍适用三例通过"));
    assert_ne!(f(WORKER,2),0);
    assert_ne!(f(CAP,1),0);
    assert_eq!(f(CAP,2),0);
    assert_eq!(entry(&file,"A")["state"], "approved");
    assert_eq!(entry(&file,"B")["state"], "start");
    assert!(!file.with_file_name("wiki/raw").exists());
}

#[test]
fn simultaneous_writers_do_not_lose_orders_or_double_assign() {
    let file=setup("parallel");
    let threads: Vec<_>=(0..10).map(|i|{
        let path=file.clone();
        std::thread::spawn(move || call(&path,&format!("assign A{i} --from cap1:cap1 --to cap1:footman{} --title t {BASIS}",1+i%2)))
    }).collect();
    assert_eq!(threads.into_iter().map(|t|t.join().unwrap()).filter(|rc|*rc==0).count(),2);
    assert_eq!(dispatch::load(&file).unwrap().dispatches.len(),2);
}

#[test]
fn recover_and_timeout() {
    let file=setup("recover");
    assert_eq!(call(&file,&format!("assign A --from cap1:cap1 --to cap1:footman1 --title work {BASIS}")),0);
    assert!(take(&file,WORKER).unwrap().is_some());
    maintain(&file,CAP,false,dispatch::now_ms()+10000000).unwrap();
    assert!(take(&file,CAP).unwrap().unwrap().1.contains("超时提醒"));
    assert!(take(&file,CAP).unwrap().is_none());
    let mut feed=Feed::default();
    assert!(feed.next(&file,WORKER).unwrap().is_none());
    assert!(take(&file,CAP).unwrap().unwrap().1.contains("重启"));
    assert_eq!(call(&file,"return A --from cap1:cap1 --round 1 --note resume"),0);
    assert!(!feed.next(&file,WORKER).unwrap().unwrap().0);
    assert!(route_allowed(CAP,"cap2:cap1"));
    assert!(!route_allowed(CAP,"cap2:footman1"));
}

#[test]
fn actual_lookup_required_and_changed_pages_cannot_be_reused() {
    let file = setup("lookup");
    let create = |args: &str| call(&file, &format!("direct A {DIRECT} --goal 修正队列 --tradeoff 核对单号 {args}"));
    for bad in ["", "--page notes/missing.md", "--page ../seats.json", "--query 断点 --gap 查不到断点", "--gap 临时猜测",
                "--query 不存在", "--query 不存在 --gap 暂无", "--query 队列 --tradeoff 同上", "--query 无 --gap 暂无材料"] {
        assert_ne!(create(bad),0,"{bad}");
    }
    assert!(!file.exists());
    assert_eq!(create("--query 断点"),0);
    let wiki = entry(&file,"A")["team"]["loop"]["think"]["wiki"].clone();
    assert_eq!(wiki["status"],"search");
    assert_eq!(wiki["page"],"notes/queue.md");
    assert_eq!(wiki["hits"],1);
    assert_eq!(wiki["revision"].as_str().unwrap().len(),64);
    assert!(!wiki.to_string().contains("避免重复投递"));
    assert_eq!(call(&file,&format!("submit A --from {CAP} --round 1 --note 完成核对 {RECEIPT}")),0);
    fs::write(file.with_file_name("wiki/notes/queue.md"), "新依据要求核对正文").unwrap();
    assert_ne!(call(&file,"return A --from cap1:cap1 --round 1 --note 新增样本"),0);
    assert_eq!(call(&file,"approve A --from cap1:cap1 --round 1 --note 原样本已测"),0);
    assert_ne!(call(&file,&format!("optimize A --from {CAP} --round 1 {SUMMARY} --kind reuse --note 沿用原方案")),0);
    assert_eq!(call(&file,&format!("optimize A --from {CAP} --round 1 {SUMMARY} --kind unverified --note 修订页适用性未确认")),0);
    assert_eq!(entry(&file,"A")["state"],"unverified");
}

#[test]
fn gap_and_stop_keep_the_unverified_outcome_without_replay() {
    let file = setup("gap");
    assert_eq!(call(&file, &format!("direct A {DIRECT} --goal 排查未送达 --tradeoff 不重放 --query 未送达 --gap 现有页没有中断恢复规则")),0);
    assert_eq!(entry(&file,"A")["team"]["loop"]["think"]["wiki"]["status"],"no_match");
    let mut feed = Feed::default();
    let (fresh, text) = feed.next(&file,CAP).unwrap().unwrap();
    assert!(!fresh && text.contains("重启") && text.contains("不可通过"));
    assert_ne!(call(&file,"return A --from cap1:cap1 --round 1 --note 重新核实"),0);
    assert_ne!(call(&file,"stop A --from cap1:footman1 --round 1 --note 未获授权"),0);
    assert_eq!(call(&file,"stop A --from cap1:cap1 --round 1 --note 外部结果未知"),0);
    assert!(take(&file,CAP).unwrap().unwrap().1.contains("待复盘"));
    assert!(take(&file,CAP).unwrap().is_none());
    for k in ["reuse", "add", "unverified"] {
        let rc = call(&file,&format!("optimize A --from {CAP} --round 1 --judgment 中断未覆盖 --action 核实后未重放 --kind {k} --note 缺下游回执未验证"));
        assert_eq!(rc==0,k=="unverified");
    }
    assert_eq!(entry(&file,"A")["state"],"failed");
    assert!(Feed::default().next(&file,CAP).unwrap().is_none());
    assert!(!file.with_file_name("wiki/raw").exists());
}

#[test]
fn complex_direct_requires_bound_independent_reviewer_and_owner_retrospective() {
    let file = setup("complex");
    let create = |args: &str| call(&file,&format!("direct A --title 核查边界 --complexity complex {BASIS} {args}"));
    assert_ne!(create("--from cap1:cap1 --reviewer cap2:cap1"),0);
    for reviewer in [CAP,WORKER,"cap3:cap1"] {
        assert_ne!(create(&format!("--from {CAP} --reviewer {reviewer} --reason 须原席核对")),0);
    }
    assert_ne!(create(&format!("--from {WORKER} --reviewer {OTHER} --reason 须原席核对")),0);
    assert_eq!(create(&format!("--from {CAP} --reviewer {OTHER} --reason 须原席核对")),0);
    assert!(take(&file,CAP).unwrap().is_none());
    assert_eq!(call(&file,&format!("submit A --from {CAP} --round 1 --note 边界无误 {RECEIPT}")),0);
    assert!(take(&file,CAP).unwrap().is_none());
    assert!(take(&file,OTHER).unwrap().unwrap().1.contains("本地3例通过"));
    assert_ne!(call(&file,"approve A --from cap1:cap1 --round 1 --note 作者自验"),0);
    assert_eq!(call(&file,"approve A --from cap2:cap1 --round 1 --note 独立核实三例"),0);
    assert!(take(&file,OTHER).unwrap().is_none());
    assert!(take(&file,CAP).unwrap().unwrap().1.contains("待复盘"));
    assert_ne!(call(&file,&format!("optimize A --from {OTHER} --round 1 {SUMMARY} --kind reuse --note 适用本例")),0);
    assert_eq!(call(&file,&format!("optimize A --from {CAP} --round 1 {SUMMARY} --kind reuse --note 适用本例")),0);
    assert_eq!(entry(&file,"A")["team"]["loop"]["review"]["self_check"],false);
}

#[test]
fn raw_delivery_is_local_required_and_idempotent_even_across_a_crash() {
    let file = setup("raw");
    direct_approved(&file,"A");
    let raw = file.with_file_name("wiki/raw");
    let cmd = format!("optimize A --from {CAP} --round 1 {SUMMARY} --kind correct --note 退回前先核对版本");
    assert_ne!(call(&file,&format!("{cmd} --wiki-dir {}",file.with_file_name("another").display())),0);
    fs::write(&raw, "not a directory").unwrap();
    assert_ne!(call(&file,&cmd),0);
    let after_error = fs::read(&file).unwrap();
    let e = entry(&file,"A");
    assert_eq!(e["state"],"optimize");
    assert!(e["team"]["loop"]["optimize"]["raw_error"].is_string());
    assert_ne!(call(&file,&cmd.replace("correct","reuse")),0);
    assert!(take(&file,CAP).unwrap().is_none());
    fs::rename(&raw,file.with_file_name("obstruction")).unwrap();
    assert_eq!(call(&file,&cmd),0);
    let path = entry(&file,"A")["team"]["loop"]["optimize"]["raw_path"].as_str().unwrap().to_owned();
    let draft = fs::read_to_string(file.with_file_name("wiki").join(&path)).unwrap();
    for word in ["type: note", "退回前先核对版本", "第1轮", "本地3例通过", "原判断符合现场", "核对三个队列样本"] {
        assert!(draft.contains(word),"{word}");
    }
    // Simulate interruption after the draft was linked but before the final ledger rename.
    fs::write(&file,after_error).unwrap();
    assert_eq!(call(&file,&cmd),0);
    let e = entry(&file,"A");
    assert_eq!(e["state"],"approved");
    assert_eq!(e["team"]["loop"]["optimize"]["duplicate"],true);
    assert!(e["team"]["loop"]["optimize"]["raw_error"].is_null());
    assert_ne!(call(&file,&cmd),0);
    direct_approved(&file,"B");
    assert_eq!(call(&file,&cmd.replace("optimize A", "optimize B")),0);
    assert_eq!(entry(&file,"B")["team"]["loop"]["optimize"]["raw_path"],path);
    assert_eq!(fs::read_dir(raw).unwrap().count(),1);
}

#[test]
fn old_team_order_cannot_be_turned_into_a_loop_or_publish() {
    let file = setup("old");
    let old = json!({"version":1,"dispatches":[{"id":"old","from":CAP,"to":WORKER,"title":"旧单",
        "state":"start","created_at_ms":1,"team":{"pending":true,"note":""}}]});
    fs::write(&file,old.to_string()).unwrap();
    assert!(take(&file,WORKER).unwrap().unwrap().0);
    assert_eq!(call(&file,"submit old --from cap1:footman1 --round 1 --note 完成"),0);
    assert_eq!(call(&file,"approve old --from cap1:cap1 --round 1 --note 旧制验收"),0);
    assert_ne!(call(&file,&format!("optimize old --from {CAP} --round 1 {SUMMARY} --kind add --note 旧单不投递")),0);
    let e = entry(&file,"old");
    assert_eq!(e["state"],"approved");
    assert!(e["team"].get("loop").is_none());
    assert!(!file.with_file_name("wiki/raw").exists());
}

fn begin_retry(file: &Path) {
    assert_eq!(call(file,&format!("assign R --from {CAP} --to {WORKER} --title 重放测试 {BASIS}")),0);
}

fn report(file: &Path, round: u32, op: &str) {
    assert!(take(file,WORKER).unwrap().is_some());
    assert_eq!(call(file,&format!("{op} R --from {WORKER} --round {round} --note 第{round}次实测 --evidence 样本{round} --deviation 见证据 --suggestion 核对轮次")),0);
}

fn retry(file: &Path, round: u32, options: &str) -> i32 {
    call(file,&format!("return R --from {CAP} --round {round} --note 第{round}轮未通过 {options}"))
}

#[test]
fn three_blocks_survive_restart_and_stop_without_replay() {
    let file = setup("three-blocks");
    begin_retry(&file);
    for round in 1..=3 {
        report(&file,round,"block");
        assert_eq!(retry(&file,round,"") == 0,round < 3);
    }
    for opts in ["--method default", "--issue MAIN", "--issue other", "--method new", "--change 重换一轮"] {
        assert_ne!(retry(&file,3,opts),0);
    }
    let e = entry(&file,"R");
    assert_eq!(e["state"],"blocked");
    assert_eq!(e["requeues"],2);
    let c = &e["team"]["loop"];
    assert_eq!(c["escalation"]["rounds"],json!([1,2,3]));
    assert_eq!(c["history"][0]["act"]["evidence"],"样本1");
    assert_eq!(c["history"][1]["act"]["evidence"],"样本2");
    assert_eq!(c["act"]["evidence"],"样本3");
    assert!(Feed::default().next(&file,WORKER).unwrap().is_none());
    let text = Feed::default().next(&file,CAP).unwrap().unwrap().1;
    assert!(text.contains("报 J") && text.contains("stop") && text.contains("optimize"));
    assert!(Feed::default().next(&file,CAP).unwrap().is_none());
    assert_ne!(call(&file,"approve R --from cap1:cap1 --round 3 --note 尝试强行通过"),0);
    assert_eq!(call(&file,"stop R --from cap1:cap1 --round 3 --note 三轮均未恢复"),0);
    assert_eq!(call(&file,"optimize R --from cap1:cap1 --round 3 --judgment 最初假设不成立 --action 三次均有偏差 --kind unverified --note 停试后待人工核对"),0);
    let ended = entry(&file,"R");
    assert_eq!(ended["state"],"failed");
    assert_eq!(ended["team"]["loop"]["escalation"]["rounds"],json!([1,2,3]));
    assert!(take(&file,CAP).unwrap().is_none());
}

#[test]
fn third_rejection_is_persisted_per_issue_and_a_real_method_change_can_recover() {
    let file = setup("issue-rejection");
    begin_retry(&file);
    report(&file,1,"submit");
    assert_eq!(retry(&file,1,"--issue elsewhere --change 先核对另一个回执缺失问题"),0);
    report(&file,2,"block");
    assert_eq!(retry(&file,2,"--issue main --change 返回原先的重放问题"),0);
    report(&file,3,"block");
    assert!(entry(&file,"R")["team"]["loop"]["escalation"].is_null());
    assert_eq!(retry(&file,3,""),0);
    report(&file,4,"submit");
    assert_ne!(retry(&file,4,""),0);
    let e = entry(&file,"R");
    assert_eq!(e["state"],"blocked");
    assert_eq!(e["team"]["loop"]["escalation"]["rounds"],json!([1,3,4]));
    assert_ne!(call(&file,"approve R --from cap1:cap1 --round 4 --note 不能取消打回"),0);
    assert!(take(&file,WORKER).unwrap().is_none());
    assert_eq!(retry(&file,4,"--method compare --change 改用只读逐条比对代替重放"),0);
    let e = entry(&file,"R");
    assert_eq!(e["team"]["loop"]["retry"]["method"],"compare");
    assert_eq!(e["team"]["loop"]["history"][3]["escalation"]["rounds"],json!([1,3,4]));
    report(&file,5,"submit");
    assert_eq!(call(&file,"approve R --from cap1:cap1 --round 5 --note 独立比对通过"),0);
    assert_eq!(call(&file,&format!("optimize R --from {CAP} --round 5 {SUMMARY} --kind reuse --note 引用页仍适用")),0);
    assert_eq!(entry(&file,"R")["state"],"approved");
}

#[test]
fn timeout_is_not_a_failure_even_after_two_failed_rounds() {
    let file = setup("retry-timeout");
    begin_retry(&file);
    for round in 1..=2 {
        report(&file, round, "block");
        assert_eq!(retry(&file,round,""),0);
    }
    maintain(&file,CAP,false,dispatch::now_ms()+10000000).unwrap();
    assert!(take(&file,CAP).unwrap().unwrap().1.contains("超时提醒"));
    assert_eq!(retry(&file,3,""),0);
    report(&file,4,"block");
    assert_eq!(entry(&file,"R")["team"]["loop"]["escalation"]["rounds"],json!([1,2,4]));
    assert_ne!(retry(&file,4,""),0);
}

fn bind(file: &Path, seat: &str, person: &str) {
    let path = file.with_file_name("seats.json");
    let mut doc = seats::load(&path).unwrap();
    doc.bindings.iter_mut().find(|b| b.seat == seat).unwrap().person = person.into();
    seats::save(&path,&doc).unwrap();
}

#[test]
fn complex_delegation_rechecks_live_bindings_and_remembers_the_author() {
    let file = setup("assign-bindings");
    bind(&file, WORKER, "cap1");
    assert_ne!(call(&file,&format!("assign R --from {CAP} --to {WORKER} --title 复杂委派 {BASIS}")),0);
    bind(&file, CAP, "");
    bind(&file, WORKER, "");
    begin_retry(&file); // Neither empty binding establishes identity.
    bind(&file, WORKER, "at-accept");
    assert!(take(&file,WORKER).unwrap().is_some());
    bind(&file, WORKER, "at-submit");
    assert_eq!(call(&file,&format!("submit R --from {WORKER} --round 1 --note 实测已交 {RECEIPT}")),0);
    let approve = || call(&file,"approve R --from cap1:cap1 --round 1 --note 本轮独立复核通过");
    bind(&file, WORKER, "replacement");
    for author in ["at-accept", "at-submit", "replacement"] {
        bind(&file, CAP, author);
        assert_ne!(approve(),0);
        assert_eq!(entry(&file,"R")["state"],"review");
    }
    bind(&file, CAP, "independent");
    assert_eq!(approve(),0);
    assert_eq!(entry(&file,"R")["state"],"optimize");
}

#[test]
fn complex_direct_rejects_a_swapped_author_even_after_restart() {
    let file = setup("direct-bindings");
    let create = || call(&file,&format!("direct D --from {CAP} --title 复杂亲办 --reason 核对原席配置 --complexity complex --reviewer {OTHER} {BASIS}"));
    bind(&file, OTHER, "cap1");
    assert_ne!(create(),0);
    bind(&file, OTHER, "reviewer");
    assert_eq!(create(),0);
    assert_eq!(call(&file,&format!("submit D --from {CAP} --round 1 --note 亲办完成 {RECEIPT}")),0);
    bind(&file, CAP, "reviewer");
    bind(&file, OTHER, "cap1");
    assert!(Feed::default().next(&file,OTHER).unwrap().is_some());
    let approve = || call(&file,"approve D --from cap2:cap1 --round 1 --note 独立复核通过");
    assert_ne!(approve(),0);
    bind(&file, OTHER, "reviewer");
    assert_ne!(approve(),0);
    bind(&file, OTHER, "third-party");
    assert_eq!(approve(),0);
    assert_eq!(entry(&file,"D")["state"],"optimize");
}
