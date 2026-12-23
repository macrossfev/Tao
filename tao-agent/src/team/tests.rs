use super::*;
const CAP: &str = "cap1:cap1";
const WORKER: &str = "cap1:footman1";

fn setup(name: &str) -> std::path::PathBuf {
    let dir = std::env::temp_dir().join(format!("team-{name}-{}-{}",std::process::id(),dispatch::now_ms()));
    std::fs::create_dir(&dir).unwrap();
    seats::save(&dir.join("seats.json"), &seats::default_doc()).unwrap();
    dir.join("dispatch.json")
}
fn call(path: &Path, args: &str) -> i32 {
    let mut argv: Vec<_> = args.split_whitespace().map(str::to_string).collect();
    argv.extend(["--dispatch-file".into(),path.display().to_string(),"--seats-file".into(),path.with_file_name("seats.json").display().to_string()]);
    dispatch::cli_main(&argv)
}

#[test]
fn review_and_return_are_distinct_from_submission() {
    let file=setup("loop");
    let run=|s|call(&file,s);
    assert_ne!(run("assign A --from cap1:cap1 --to cap2:footman1 --title x"),0);
    assert_eq!(run("assign A --from cap1:cap1 --to cap1:footman1 --title add"),0);
    assert!(take(&file,"cap2:footman1").unwrap().is_none());
    assert_ne!(run("submit A --from cap1:footman1 --round 1 --note early"),0);
    assert!(take(&file,WORKER).unwrap().unwrap().0);
    assert!(take(&file,WORKER).unwrap().is_none());
    assert_eq!(run("block A --from cap1:footman1 --round 1 --note missing"),0);
    assert!(take(&file,CAP).unwrap().unwrap().1.contains("missing"));
    assert_ne!(run("approve A --from cap1:cap1 --round 1 --note wrong"),0);
    assert_eq!(run("return A --from cap1:cap1 --round 1 --note retry"),0);
    let (fresh,text)=take(&file,WORKER).unwrap().unwrap();
    assert!(!fresh && text.contains("retry"));
    assert_ne!(run("submit A --from cap1:footman1 --round 1 --note stale"),0);
    assert_eq!(run("submit A --from cap1:footman1 --round 2 --note done"),0);
    assert!(take(&file,CAP).unwrap().unwrap().1.contains(WORKER));
    assert_ne!(run("close A"),0);
    assert_ne!(run("approve A --from cap1:footman1 --round 2 --note self"),0);
    assert_ne!(run("assign B --from cap1:cap1 --to cap1:footman1 --title tooearly"),0);
    assert_eq!(run("approve A --from cap1:cap1 --round 2 --note checked"),0);
    assert_eq!(run("assign B --from cap1:cap1 --to cap1:footman1 --title next"),0);
}

#[test]
fn simultaneous_writers_do_not_lose_orders_or_double_assign() {
    let file=setup("parallel");
    let threads: Vec<_>=(0..10).map(|i|{
        let path=file.clone();
        std::thread::spawn(move || call(&path,&format!("assign A{i} --from cap1:cap1 --to cap1:footman{} --title t",1+i%2)))
    }).collect();
    assert_eq!(threads.into_iter().map(|t|t.join().unwrap()).filter(|rc|*rc==0).count(),2);
    assert_eq!(dispatch::load(&file).unwrap().dispatches.len(),2);
}

#[test]
fn recover_and_timeout() {
    let file=setup("recover");
    assert_eq!(call(&file,"assign A --from cap1:cap1 --to cap1:footman1 --title work"),0);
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
