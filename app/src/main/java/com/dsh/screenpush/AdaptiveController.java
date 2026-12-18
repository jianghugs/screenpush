package com.dsh.screenpush;

import android.util.Log;

/**
 * P2 自适应码率控制器。
 *
 * 判定只用两个信号，都不需要底层网络统计：
 *   1) 编码器实测输出码率（Status.bitrateKbps）——接近当前目标说明「发得出去、吃得下」
 *   2) 累计重连次数（Status.retry）——真的发不出去时才会涨
 *
 * 策略借鉴 TCP：慢启动 + 撞墙记忆。
 *   · 起跑取用户设定值的 60%，先保证稳
 *   · 连续 4 拍（20 秒）实测 ≥ 目标 90% 且没重连 → 升 15%
 *   · 一旦重连 → 立刻砍到 60%，并把这个档位记成「撞过的墙」，以后不再往上探
 *   · 上限 = 用户设定值（不超过 16000 kbps）；下限 = min(2000, 起跑值)，不会把极低配置抬高
 *
 * 为什么不看「实测低于目标就降」：静止画面 VBR 本来就只有目标的 20%，
 * 按那个判据会一直往下掉，一动起来就糊。
 */
public class AdaptiveController {

    public static final int MIN_KBPS = 2000;
    public static final int MAX_KBPS = 16000;

    public interface Sink { void retune(int kbps); }

    private final Sink sink;
    private final int hardMax;
    /** 本实例的下限：min(MIN_KBPS, 起跑值)，保证不会把低于 2000 的用户配置抬上去 */
    private final int floorKbps;
    private final long startMs = System.currentTimeMillis();

    private int cur;
    private int lastRetry;
    private int fullTicks = 0;
    private int failCeil = Integer.MAX_VALUE;
    private int ups = 0, downs = 0;

    public AdaptiveController(int userKbps, int maxKbps, Sink sink) {
        this.sink = sink;
        this.hardMax = Math.max(1, Math.min(MAX_KBPS, maxKbps));
        int start = userKbps * 60 / 100;
        this.floorKbps = Math.min(MIN_KBPS, Math.max(1, Math.min(this.hardMax, start)));
        this.cur = Math.max(this.floorKbps, Math.min(this.hardMax, start));
    }

    /** 慢启动值：用户设定值的 60%，夹在 [floor, hardMax] 内；起播编码码率应与它一致 */
    public static int slowStartKbps(int userKbps) {
        int max = Math.max(500, Math.min(userKbps, MAX_KBPS));
        int start = Math.max(1, userKbps * 60 / 100);
        int floor = Math.min(MIN_KBPS, Math.max(1, Math.min(max, start)));
        return Math.max(floor, Math.min(max, start));
    }

    public int current() { return cur; }
    public int ups() { return ups; }
    public int downs() { return downs; }

    /** 每 5 秒一拍：actual = 编码器实测 kbps，retry = 累计重连次数 */
    public void onTick(int actual, int retry) {
        if (retry > lastRetry) {
            lastRetry = retry;
            markWall();
            return;
        }
        lastRetry = retry;

        // 起播 15 秒内不评估：首帧、关键帧、SPS 上报会把实测码率顶得很高
        if (System.currentTimeMillis() - startMs < 15000) return;

        if (cur < ceiling() && actual > 0 && actual * 100L >= cur * 90L) {
            if (++fullTicks >= 4) { fullTicks = 0; up(); }
        } else {
            fullTicks = 0;
        }
    }

    /** 连接失败时由服务层立刻调用：不等下一拍 */
    public void onReconnect() {
        markWall();
    }

    private int ceiling() {
        return Math.min(hardMax, failCeil);
    }

    private void markWall() {
        int ceil = Math.max(floorKbps, cur * 85 / 100);
        if (ceil < failCeil) {
            failCeil = ceil;
            Log.i("DshScreen", "[adapt] 撞墙 ceil=" + failCeil);
        }
        downs++;
        fullTicks = 0;
        apply(Math.max(floorKbps, cur * 60 / 100));
    }

    private void up() {
        ups++;
        apply(Math.min(ceiling(), cur + Math.max(200, cur * 15 / 100)));
    }

    private void apply(int kbps) {
        int v = Math.max(floorKbps, Math.min(hardMax, (kbps / 100) * 100));
        if (v == cur) return;
        Log.i("DshScreen", "[adapt] " + cur + " -> " + v + " kbps (ups=" + ups + " downs=" + downs + ")");
        cur = v;
        if (sink != null) sink.retune(v);
    }
}
