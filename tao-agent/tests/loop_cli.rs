//! Exercise the web/agent boundary in separate processes, without a live seat, API or Wiki.
use serde_json::Value;
use std::{fs, process::Command};

#[test]
fn bound_instance_and_all_change_kinds() {
    let bin = env!("CARGO_BIN_EXE_tao-agent");
    let base = std::env::temp_dir().join(format!("tao-cli-{}", std::process::id()));
    fs::create_dir(&base).unwrap();
    let wiki = base.join("wiki");
    let seats = base.join("seats.json");
    let ledger = base.join("ledger.json");
    fs::create_dir_all(wiki.join("notes")).unwrap();
    fs::write(wiki.join("notes/basis.md"), "# 测试依据\n先核单号再核轮次").unwrap();
    let init = Command::new(bin).env_clear().args(["seats", "init", "--seats-file"]).arg(&seats).output().unwrap();
    assert!(init.status.success());
    let run = |actor: &str, args: &str, ok: bool| {
        let out = Command::new(bin).env_clear().current_dir(&base)
            .env("TAO_AGENT_SEAT", actor).env("TAO_AGENT_WIKI_DIR", &wiki)
            .env("TAO_AGENT_SEATS_FILE", &seats).env("TAO_AGENT_DISPATCH_FILE", &ledger)
            .arg("dispatch").args(args.split_whitespace()).output().unwrap();
        assert_eq!(out.status.success(),ok,"{args}: {}",String::from_utf8_lossy(&out.stderr));
        String::from_utf8(out.stdout).unwrap()
    };
    let cap = "cap1:cap1";
    let worker = "cap1:footman1";
    run(worker,"register old --from cap1:cap1 --to cap1:footman1",false);
    run(worker,"overview --dispatch-file alternate",false);
    run(cap,"overview --wiki-dir alternate",false);
    run(cap,"overview --seats-file alternate",false);
    assert!(!ledger.exists());
    for kind in ["add","correct","supplement","simplify","retire"] {
        run(cap, &format!("direct {kind} --title 排查重复投递 --goal 避免重放 --tradeoff 限本次任务 --page notes/basis.md --reason 仅核对本人输出 --complexity simple"), true);
        run(cap, &format!("submit {kind} --round 1 --note 三轮通过 --evidence 三轮样本无重复 --deviation 无 --suggestion 增加版本核对"), true);
        run(worker, &format!("approve {kind} --from {cap} --round 1 --note 冒名验收"), false);
        run(cap, &format!("approve {kind} --round 1 --note 逐轮自检完成"), true);
        let command = format!("optimize {kind} --round 1 --kind {kind} --judgment 单号判断正确 --action 三轮退回无重放 --note {kind}核对轮次规则");
        run(worker, &command, false);
        run(cap, &command, true);
        let e: Value = serde_json::from_str(&run(cap, &format!("show {kind}"),true)).unwrap();
        assert_eq!(e["state"], "approved");
        let ticket = &e["team"]["loop"]["optimize"];
        assert_eq!(ticket["kind"],kind);
        assert!(wiki.join(ticket["raw_path"].as_str().unwrap()).is_file());
    }
    assert_eq!(fs::read_dir(wiki.join("raw")).unwrap().count(),5);
    assert!(run(cap,"overview",true).contains("在途 0 单"));
    fs::remove_dir_all(base).unwrap();
}
