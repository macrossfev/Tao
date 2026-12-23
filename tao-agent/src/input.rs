//! 标准输入「按到达间隔并块」的读法（测装一致·传文件班 UPL-2）。
//!
//! 自研席位的终端是行规范模式：一回车一行。后端把带附件的整段话（人的话＋空行＋附件抬头＋
//! 序号行＋读法）、打字通道的新单包装、人在终端里粘贴的多段文字，都是一口气写进终端的好几行。
//! 原先读线程一行一句：一段话被拆成好几条用户消息、各自回一轮（传文件量尺六条红的根）。
//! 这里给每行记到达时刻：相邻两行到得够近（间隔不超过 `MERGE_GAP`）就并成一块，一块才算一句；
//! 隔得远的行（人一句一句敲）照旧各算各的。
//! 有两种块只含它自己、后面的行不并进来：首行是斜杠命令的；打字通道的包装单收尾标记已经到了的
//! ——后端常紧接着再发下一句，不能并进去。这两种块单到时也不等间隔、读到当场交出。
//! 只改「怎么读」：通道里送出去的仍是「一项＝一句」，后面的先到队列、提问答案来源都不用动。
//! 空行的规矩照旧：单到的空行不算一句话；夹在一段话当中的空行留着（段落隔开），头尾的去掉。

use std::time::{Duration, Instant};

/// 相邻两行到得比这个近就算同一段话。依据（2026-12-18 实测，队长留底
/// `leader-notes/f84b02fa/upl2ev/NOTES.md`）：后端两条调用相隔约 0.35 毫秒、命令行回落路约 20 毫秒，
/// 一段话的各行不到 1 毫秒到齐；人手两句至少隔几百毫秒。
pub const MERGE_GAP: Duration = Duration::from_millis(200);

/// 这一块到此刻只含它自己、后面的行不并进来吗：首行是斜杠命令；或者它已经是一个完整的
/// 打字通道包装单（`msg::parse_wrap` 认得出——收尾标记到了这张单就完了）。
fn is_standalone(block: &str) -> bool {
    let head = block.split('\n').next().unwrap_or("");
    head.trim_start().starts_with('/') || crate::msg::parse_wrap(block).is_some()
}

/// 把带到达时刻的行并成块。不碰任何输入输出——时刻由调用方给，单测拿假时钟喂。
#[derive(Debug)]
pub struct BlockMerger {
    gap: Duration,
    /// 在攒的块：已并进来的原文（各行以换行相连）与最后一行的到达时刻
    pending: Option<(String, Instant)>,
}

impl BlockMerger {
    pub fn new(gap: Duration) -> BlockMerger {
        BlockMerger { gap, pending: None }
    }

    /// 有在攒的块吗（有就该等到间隔用完或者下一行到来）
    pub fn pending(&self) -> bool {
        self.pending.is_some()
    }

    /// 在攒的块是命令类吗（只含它自己：首行是斜杠命令，或者已是完整的包装单）——是就不必等间隔
    pub fn pending_is_standalone(&self) -> bool {
        self.pending.as_ref().map(|(buf, _)| is_standalone(buf)).unwrap_or(false)
    }

    /// 还该等多久才敢把在攒的块当完（`now` 已过点就是 0）
    pub fn wait_left(&self, now: Instant) -> Duration {
        match self.pending {
            Some((_, last)) => (last + self.gap).saturating_duration_since(now),
            None => Duration::ZERO,
        }
    }

    /// 喂一行（不含行尾换行）。回 `Some`＝攒出了一块、可以交出去了；回 `None`＝还在攒，
    /// 或者这一行是空行、不成句。
    pub fn push(&mut self, line: &str, at: Instant) -> Option<String> {
        let bare = line.trim();
        match self.pending {
            None => {
                if bare.is_empty() {
                    return None; // 空行不算一句话（旧规矩照旧）
                }
                self.pending = Some((line.to_string(), at));
                None
            }
            Some(_) => {
                let (buf, last) = self.pending.as_ref().unwrap();
                let too_late = at.saturating_duration_since(*last) > self.gap;
                let standalone = is_standalone(buf);
                if too_late || standalone {
                    // 隔得远（或上一块只含它自己）：上一块到此为止；这一行另起一块（空行不起）
                    let (done, _) = self.pending.take().unwrap();
                    let done = done.trim().to_string();
                    if !bare.is_empty() {
                        self.pending = Some((line.to_string(), at));
                    }
                    Some(done)
                } else {
                    let (buf, last) = self.pending.as_mut().unwrap();
                    buf.push('\n');
                    buf.push_str(line);
                    *last = at;
                    None
                }
            }
        }
    }

    /// 把在攒的块交出来（等够了，或者标准输入关了）。空块回 `None`。
    pub fn flush(&mut self) -> Option<String> {
        self.pending
            .take()
            .map(|(buf, _)| buf.trim().to_string())
            .filter(|s| !s.is_empty())
    }
}

/// 字节源：正式运行接标准输入（`StdinRaw`），单测接自己的假源。
pub trait RawSource {
    /// 等到有下文可读；最多等 `timeout`（`None`＝一直等）。回 true＝有下文（或出了错，交给 `read` 定），
    /// false＝等到头还没来。
    fn poll(&mut self, timeout: Option<Duration>) -> bool;
    /// 读一段到 `buf`。回 `None`＝读不了（当标准输入关了）、`Some(0)`＝EOF、`Some(n)`＝读了 n 字节。
    fn read(&mut self, buf: &mut [u8]) -> Option<usize>;
}

/// 把字节源里的行按到达间隔并成块送出去：每块调一次 `send(Some(块))`，标准输入关了（或读不了）
/// 最后调一次 `send(None)`。`send` 回 false＝收方不要了，就此停手。
/// `now` 给「现在」——正式运行是 `Instant::now`，单测给假时钟。一回读进来的各行算同一时刻到。
pub fn pump<R: RawSource>(
    src: &mut R,
    gap: Duration,
    now: &dyn Fn() -> Instant,
    mut send: impl FnMut(Option<String>) -> bool,
) {
    let mut merger = BlockMerger::new(gap);
    let mut leftover: Vec<u8> = Vec::new(); // 末尾还没换行的半截
    let mut buf = [0u8; 8192];
    loop {
        let timeout = if merger.pending() {
            Some(merger.wait_left(now()))
        } else {
            None
        };
        let readable = match timeout {
            Some(t) => !t.is_zero() && src.poll(Some(t)),
            None => src.poll(None),
        };
        if !readable {
            // 等够了还没来：在攒的块到此为止
            if let Some(block) = merger.flush() {
                if !send(Some(block)) {
                    return;
                }
            }
            continue;
        }
        let n = src.read(&mut buf).unwrap_or(0);
        if n == 0 {
            // 标准输入关了：末尾没换行的半截也算一行（同 read_line），在攒的块交出来
            if !leftover.is_empty() {
                let line = String::from_utf8_lossy(&leftover).into_owned();
                leftover.clear();
                if let Some(block) = merger.push(&line, now()) {
                    if !send(Some(block)) {
                        return;
                    }
                }
            }
            if let Some(block) = merger.flush() {
                if !send(Some(block)) {
                    return;
                }
            }
            let _ = send(None);
            return;
        }
        let at = now();
        leftover.extend_from_slice(&buf[..n]);
        while let Some(i) = leftover.iter().position(|&b| b == b'\n') {
            let line = String::from_utf8_lossy(&leftover[..i]).into_owned();
            leftover.drain(..=i);
            if let Some(block) = merger.push(&line, at) {
                if !send(Some(block)) {
                    return;
                }
            }
        }
        // 这一回读完、在攒的块是命令类：它只含自己，不必等间隔，当场交出。缘由：后端重启席位靠发 /exit
        // 让引擎退（接入 AI 时七个席位各来一回），命令也等一个间隔会把那一步推过向导量尺的 60 秒线。
        if merger.pending_is_standalone() {
            if let Some(block) = merger.flush() {
                if !send(Some(block)) {
                    return;
                }
            }
        }
    }
}

/// 标准输入（文件描述符 0）的字节源：`poll`＋`read`，不走 `std::io::stdin()` 的行缓冲——
/// 一回读到的各行才算同一时刻到，缓冲里剩的半截行由 `pump` 自己管。
pub struct StdinRaw;

impl RawSource for StdinRaw {
    fn poll(&mut self, timeout: Option<Duration>) -> bool {
        let deadline = timeout.map(|t| Instant::now() + t);
        loop {
            let ms: i32 = match deadline {
                Some(d) => d
                    .saturating_duration_since(Instant::now())
                    .as_millis()
                    .min(i32::MAX as u128) as i32,
                None => -1,
            };
            let mut pfd = libc::pollfd {
                fd: libc::STDIN_FILENO,
                events: libc::POLLIN,
                revents: 0,
            };
            let rc = unsafe { libc::poll(&mut pfd, 1, ms) };
            if rc > 0 {
                return pfd.revents & (libc::POLLIN | libc::POLLHUP | libc::POLLERR) != 0;
            }
            if rc == 0 {
                return false;
            }
            // rc < 0：被信号打断（停下功能 DEV-TAO-4 的 SIGINT 不带 SA_RESTART）就接着等剩下的时间；
            // 别的错交给 read 定
            if std::io::Error::last_os_error().kind() != std::io::ErrorKind::Interrupted {
                return true;
            }
        }
    }

    fn read(&mut self, buf: &mut [u8]) -> Option<usize> {
        loop {
            let rc = unsafe {
                libc::read(
                    libc::STDIN_FILENO,
                    buf.as_mut_ptr() as *mut libc::c_void,
                    buf.len(),
                )
            };
            if rc >= 0 {
                return Some(rc as usize);
            }
            if std::io::Error::last_os_error().kind() != std::io::ErrorKind::Interrupted {
                return None;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;
    use std::rc::Rc;
    use std::sync::OnceLock;

    const GAP: Duration = Duration::from_millis(200);
    /// 假源里「标准输入什么时候关」缺省放在很远：先量各块在等待间隔上交出来的时刻
    const FAR: u128 = 10_000;

    /// 假时刻共用的基准点：以它为起点往后 x 毫秒（各次取「现在」会差几微秒，不共用就算不准整数毫秒）
    fn base() -> Instant {
        static B: OnceLock<Instant> = OnceLock::new();
        *B.get_or_init(Instant::now)
    }

    fn at(x: u64) -> Instant {
        base() + Duration::from_millis(x)
    }

    /// 把几行（相对时刻毫秒、内容）依次喂进去，收集交出来的块（喂完交掉在攒的那块）
    fn run(lines: &[(u64, &str)], gap: Duration) -> Vec<String> {
        let mut m = BlockMerger::new(gap);
        let mut out = Vec::new();
        for (t, l) in lines {
            if let Some(b) = m.push(l, at(*t)) {
                out.push(b);
            }
        }
        if let Some(b) = m.flush() {
            out.push(b);
        }
        out
    }

    const REAL: &[(u64, &str)] = &[
        (0, "带附件发话，量 A2。"),
        (0, ""),
        (1, "【附件】1 个文件（工作台自动附上）："),
        (1, "1. /share/上传/20261218-b886188c/w45样例.docx"),
        (2, "（附件读法：略）"),
    ];
    const REAL_ONE: &str = "带附件发话，量 A2。\n\n【附件】1 个文件（工作台自动附上）：\n1. /share/上传/20261218-b886188c/w45样例.docx\n（附件读法：略）";
    const WRAP2: &str = "<tao:message from=\"veda\" mode=\"new\">第一行\n第二行</tao:message>";

    // ---- 并块（纯逻辑，时刻直接给）----

    #[test]
    fn test_burst_lines_are_one_block() {
        assert_eq!(run(REAL, GAP), vec![REAL_ONE.to_string()]);
    }

    #[test]
    fn test_lines_far_apart_are_separate() {
        assert_eq!(
            run(&[(0, "句一"), (900, "句二"), (1500, "句三")], GAP),
            vec!["句一", "句二", "句三"]
        );
    }

    #[test]
    fn test_gap_boundary() {
        // 恰到间隔：并；过了一毫秒：不并
        assert_eq!(run(&[(0, "甲"), (200, "乙")], GAP), vec!["甲\n乙"]);
        assert_eq!(run(&[(0, "甲"), (201, "乙")], GAP), vec!["甲", "乙"]);
    }

    #[test]
    fn test_slash_command_is_its_own_block() {
        assert_eq!(
            run(&[(0, "/clear"), (1, "接着的一句话"), (2, "再一句")], GAP),
            vec!["/clear", "接着的一句话\n再一句"]
        );
        assert_eq!(run(&[(0, "/save 名字"), (1, "话")], GAP), vec!["/save 名字", "话"]);
        // 斜杠前面带空格也算命令
        assert_eq!(run(&[(0, "  /skills"), (1, "话")], GAP), vec!["/skills", "话"]);
    }

    #[test]
    fn test_slash_line_in_the_middle_stays_in_block() {
        assert_eq!(
            run(&[(0, "贴一段配置"), (1, "/etc/hosts 里的一行"), (2, "完")], GAP),
            vec!["贴一段配置\n/etc/hosts 里的一行\n完"]
        );
    }

    #[test]
    fn test_complete_wrapped_order_is_its_own_block() {
        let w = "<tao:message from=\"veda\" mode=\"new\">新单正文</tao:message>";
        assert_eq!(run(&[(0, w), (1, "紧跟的一句")], GAP), vec![w.to_string(), "紧跟的一句".to_string()]);
    }

    #[test]
    fn test_multiline_wrapped_order_is_one_block() {
        // 包装单跨两行：原先首行单独去认、认不出；整块到了就认得出，后面紧跟的另算一块
        let out = run(&[(0, "<tao:message from=\"veda\" mode=\"new\">第一行"), (1, "第二行</tao:message>"), (2, "别的")], GAP);
        assert_eq!(out, vec![WRAP2.to_string(), "别的".to_string()]);
        assert_eq!(
            crate::msg::parse_wrap(&out[0]).map(|(_, m, inner)| (m, inner)),
            Some(("new".to_string(), "第一行\n第二行".to_string()))
        );
    }

    #[test]
    fn test_wrapped_order_with_blank_line_inside() {
        // 包装单正文里的空行留着
        let out = run(
            &[(0, "<tao:message from=\"veda\">上"), (1, ""), (2, "下</tao:message>"), (3, "再一句"), (4, "又一句")],
            GAP,
        );
        assert_eq!(out.len(), 2);
        assert_eq!(out[0], "<tao:message from=\"veda\">上\n\n下</tao:message>");
        assert_eq!(crate::msg::parse_wrap(&out[0]).map(|(_, _, inner)| inner), Some("上\n\n下".to_string()));
        assert_eq!(out[1], "再一句\n又一句");
    }

    #[test]
    fn test_empty_line_alone_is_dropped() {
        assert!(run(&[(0, ""), (500, "   "), (900, "\t")], GAP).is_empty());
        let mut m = BlockMerger::new(GAP);
        assert_eq!(m.push("", at(0)), None);
        assert!(!m.pending());
        assert_eq!(m.flush(), None);
    }

    #[test]
    fn test_empty_lines_around_block_are_trimmed() {
        assert_eq!(run(&[(0, ""), (1, "话"), (2, "")], GAP), vec!["话"]);
        assert_eq!(run(&[(0, "  话  "), (1, "")], GAP), vec!["话"]);
    }

    #[test]
    fn test_earlier_block_is_trimmed_too() {
        // 不是最后一块的，交出去时同样去掉头尾空白
        assert_eq!(run(&[(0, "  甲  "), (400, "  乙")], GAP), vec!["甲", "乙"]);
    }

    #[test]
    fn test_interior_blank_line_is_kept() {
        assert_eq!(run(&[(0, "上段"), (1, ""), (2, "下段")], GAP), vec!["上段\n\n下段"]);
    }

    #[test]
    fn test_single_line() {
        assert_eq!(run(&[(0, "就一句")], GAP), vec!["就一句"]);
    }

    #[test]
    fn test_many_lines() {
        let lines: Vec<(u64, String)> = (0..300).map(|i| (0, format!("第{}行", i))).collect();
        let refs: Vec<(u64, &str)> = lines.iter().map(|(t, s)| (*t, s.as_str())).collect();
        let out = run(&refs, GAP);
        assert_eq!(out.len(), 1);
        assert_eq!(out[0].lines().count(), 300);
        assert_eq!(out[0].lines().next(), Some("第0行"));
    }

    #[test]
    fn test_line_arriving_after_gap_ends_previous_and_starts_new() {
        let mut m = BlockMerger::new(GAP);
        assert_eq!(m.push("甲", at(0)), None);
        assert!(m.pending());
        assert_eq!(m.push("乙", at(400)), Some("甲".to_string())); // 隔得远：甲交出来，乙另起一块
        assert!(m.pending());
        assert_eq!(m.flush(), Some("乙".to_string()));
        assert!(!m.pending());
        assert_eq!(m.flush(), None);
    }

    #[test]
    fn test_empty_line_after_gap_ends_block() {
        let mut m = BlockMerger::new(GAP);
        assert_eq!(m.push("甲", at(0)), None);
        assert_eq!(m.push("", at(400)), Some("甲".to_string())); // 只按了一下回车：甲算完，空行不成块
        assert!(!m.pending());
        assert_eq!(m.flush(), None);
    }

    #[test]
    fn test_wait_left_counts_from_last_line() {
        let mut m = BlockMerger::new(GAP);
        assert_eq!(m.wait_left(at(0)), Duration::ZERO); // 没在攒的块：不用等
        m.push("甲", at(1000));
        assert_eq!(m.wait_left(at(1100)), Duration::from_millis(100));
        assert_eq!(m.wait_left(at(1200)), Duration::ZERO);
        assert_eq!(m.wait_left(at(5000)), Duration::ZERO);
        m.push("乙", at(1150));
        assert_eq!(m.wait_left(at(1200)), Duration::from_millis(150)); // 从最后一行算
    }

    #[test]
    fn test_gap_is_200ms() {
        assert_eq!(MERGE_GAP, Duration::from_millis(200));
    }

    // ---- 读入泵：假字节源＋假时钟（毫秒）----

    /// 假字节源：各段字节在给定时刻（毫秒）到；都读完后，到 `eof_at` 那一刻标准输入才关
    struct FakeSource {
        clock: Rc<Cell<u128>>,
        chunks: Vec<(u128, Vec<u8>)>,
        eof_at: u128,
        polls: u32,
    }

    impl RawSource for FakeSource {
        fn poll(&mut self, timeout: Option<Duration>) -> bool {
            self.polls += 1;
            assert!(self.polls < 5000, "读入泵没完没了地轮询");
            let now = self.clock.get();
            let next = self.chunks.first().map(|c| c.0).unwrap_or(self.eof_at);
            if next <= now {
                return true;
            }
            let until = match timeout {
                None => {
                    self.clock.set(next); // 不限等待：钟拨到下一事项
                    return true;
                }
                Some(d) => now.saturating_add(d.as_millis()),
            };
            if next <= until {
                self.clock.set(next);
                true
            } else {
                self.clock.set(until);
                false
            }
        }

        fn read(&mut self, buf: &mut [u8]) -> Option<usize> {
            match self.chunks.first() {
                Some((t, _)) if *t <= self.clock.get() => {
                    let data = self.chunks.remove(0).1;
                    assert!(data.len() <= buf.len(), "测试数据一次读不完");
                    buf[..data.len()].copy_from_slice(&data);
                    Some(data.len())
                }
                _ => Some(0),
            }
        }
    }

    /// 喂几段字节（EOF 放在 FAR），收集送出去的各项连同交出去的时刻（毫秒）
    fn pump_run(chunks: Vec<(u128, Vec<u8>)>) -> Vec<(u128, Option<String>)> {
        pump_run_eof(chunks, FAR)
    }

    fn pump_run_eof(chunks: Vec<(u128, Vec<u8>)>, eof_at: u128) -> Vec<(u128, Option<String>)> {
        let clock = Rc::new(Cell::new(0u128));
        let c2 = clock.clone();
        let c3 = clock.clone();
        let mut src = FakeSource { clock: clock.clone(), chunks, eof_at, polls: 0 };
        let mut out = Vec::new();
        pump(
            &mut src,
            GAP,
            &move || base() + Duration::from_millis(c2.get() as u64),
            |it| {
                out.push((c3.get(), it));
                true
            },
        );
        out
    }

    fn b(s: &str) -> Vec<u8> {
        s.as_bytes().to_vec()
    }

    fn some(s: &str) -> Option<String> {
        Some(s.to_string())
    }

    #[test]
    fn test_pump_burst_is_one_block_then_eof() {
        assert_eq!(
            pump_run(vec![(0, b("话\n\n抬头\n路径\n读法\n"))]),
            vec![(200, some("话\n\n抬头\n路径\n读法")), (FAR, None)]
        );
    }

    #[test]
    fn test_pump_lines_in_separate_reads_within_gap_merge() {
        // 行隔着回车分成两回读进来（后端发完字隔一拍才发回车），只要到得近就并；等待从末行算
        assert_eq!(
            pump_run(vec![(0, b("话\n\n抬头\n路径\n")), (20, b("读法\n"))]),
            vec![(220, some("话\n\n抬头\n路径\n读法")), (FAR, None)]
        );
    }

    #[test]
    fn test_pump_slow_typing_is_separate() {
        assert_eq!(
            pump_run(vec![(0, b("句一\n")), (600, b("句二\n"))]),
            vec![(200, some("句一")), (800, some("句二")), (FAR, None)]
        );
    }

    #[test]
    fn test_pump_single_line_waits_full_gap() {
        // 单独一句：等满间隔才交出去（不多等也不少等）
        assert_eq!(pump_run(vec![(0, b("就一句\n"))]), vec![(200, some("就一句")), (FAR, None)]);
    }

    #[test]
    fn test_pump_eof_with_unterminated_line() {
        assert_eq!(pump_run_eof(vec![(0, b("半截话没回车"))], 50), vec![(50, some("半截话没回车")), (50, None)]);
    }

    #[test]
    fn test_pump_eof_while_block_is_pending() {
        // 话进来了、还没等满间隔标准输入就关了：在攒的块当场交出来，再报关了
        assert_eq!(pump_run_eof(vec![(0, b("一句话\n"))], 50), vec![(50, some("一句话")), (50, None)]);
    }

    #[test]
    fn test_pump_empty_input() {
        assert_eq!(pump_run_eof(vec![], 0), vec![(0, None)]);
    }

    #[test]
    fn test_pump_only_empty_lines() {
        assert_eq!(pump_run(vec![(0, b("\n\n\n"))]), vec![(FAR, None)]);
    }

    #[test]
    fn test_pump_slash_then_text_fast() {
        // 后端先发 /clear 紧接着发话（同一回读到）：命令当场交出去，话另起一块
        assert_eq!(
            pump_run(vec![(0, b("/clear\n紧接着的一句话\n"))]),
            vec![(0, some("/clear")), (200, some("紧接着的一句话")), (FAR, None)]
        );
    }

    #[test]
    fn test_pump_multiline_wrapper_then_text_fast() {
        assert_eq!(
            pump_run(vec![(0, b("<tao:message from=\"veda\" mode=\"new\">第一行\n第二行</tao:message>\n紧接着的一句话\n"))]),
            vec![(0, some(WRAP2)), (200, some("紧接着的一句话")), (FAR, None)]
        );
    }

    #[test]
    fn test_pump_lone_slash_command_does_not_wait() {
        // 后端发 /exit 让引擎退：单到的斜杠命令不等间隔、当场交出
        assert_eq!(pump_run(vec![(0, b("/exit\n"))]), vec![(0, some("/exit")), (FAR, None)]);
    }

    #[test]
    fn test_pump_slash_command_with_arg_does_not_wait() {
        assert_eq!(pump_run(vec![(0, b("/save 名字\n"))]), vec![(0, some("/save 名字")), (FAR, None)]);
    }

    #[test]
    fn test_pump_lone_wrapped_order_does_not_wait() {
        // 单到的完整包装单同理：后端紧接着就会发下一句，不让它在间隔里占着
        let w = "<tao:message from=\"veda\" mode=\"new\">新单正文</tao:message>";
        assert_eq!(pump_run(vec![(0, b(&format!("{}\n", w)))]), vec![(0, some(w)), (FAR, None)]);
    }

    #[test]
    fn test_pump_double_enter_after_message() {
        // 话发出去紧接着多按一下回车：多出的空行并进去、头尾去掉，还是一句
        assert_eq!(pump_run(vec![(0, b("一句话\n")), (30, b("\n"))]), vec![(230, some("一句话")), (FAR, None)]);
    }

    #[test]
    fn test_pump_partial_line_joins_next_read() {
        assert_eq!(pump_run(vec![(0, b("前半")), (5, b("后半\n"))]), vec![(205, some("前半后半")), (FAR, None)]);
    }

    #[test]
    fn test_pump_invalid_utf8_is_replaced_not_fatal() {
        // 原先读到不合 UTF-8 的字节当 EOF、读线程就死了；现在换成替换符接着读
        assert_eq!(pump_run(vec![(0, vec![b'a', 0xff, b'b', b'\n'])]), vec![(200, some("a\u{fffd}b")), (FAR, None)]);
    }

    #[test]
    fn test_pump_stops_when_receiver_is_gone() {
        let clock = Rc::new(Cell::new(0u128));
        let mut src = FakeSource { clock: clock.clone(), chunks: vec![(0, b("甲\n")), (300, b("乙\n"))], eof_at: FAR, polls: 0 };
        let c2 = clock.clone();
        let mut got = Vec::new();
        pump(&mut src, GAP, &move || base() + Duration::from_millis(c2.get() as u64), |it| {
            got.push(it);
            false
        });
        // 只送了这一块就停手：后面的行不再读、也不报「关了」
        assert_eq!(got, vec![some("甲")]);
    }

    #[test]
    fn test_pump_long_read_is_split_into_lines() {
        let text: String = (0..500).map(|i| format!("行{}\n", i)).collect();
        let out = pump_run(vec![(0, text.into_bytes())]);
        assert_eq!(out.len(), 2);
        assert_eq!(out[0].0, 200);
        assert_eq!(out[0].1.as_ref().map(|s| s.lines().count()), Some(500));
        assert_eq!(out[1], (FAR, None));
    }

    #[test]
    fn test_pump_chunked_bytes_of_one_line_join() {
        // 一行分三段到：量拼接不出错、时刻按成行那一回算
        assert_eq!(
            pump_run(vec![(0, b("前")), (5, b("中后")), (9, b("\n"))]),
            vec![(209, some("前中后")), (FAR, None)]
        );
    }
}
