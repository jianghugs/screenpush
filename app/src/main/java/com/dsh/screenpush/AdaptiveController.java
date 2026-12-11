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
 *   · 全程限制在 2000–16000 kbps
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
    private final long startMs = System.currentTimeMillis();

    private int cur;
    private int lastRetry;
    private int fullTicks = 0;
    private int failCeil = Integer.MAX_VALUE;
    private int ups = 0, downs = 0;

    public AdaptiveController(int userKbps, int maxKbps, Sink sink) {
        this.sink = sink;
        this.hardMax = Math.max(MIN_KBPS, Math.min(MAX_KBPS, maxKbps));
        int start = userKbps * 60 / 100;
        this.cur = Math.max(MIN_KBPS, Math.min(this.hardMax, start));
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
        int ceil = Math.max(MIN_KBPS, cur * 85 / 100);
        if (ceil < failCeil) {
            failCeil = ceil;
            Log.i("DshScreen", "[adapt] 撞墙 ceil=" + failCeil);
        }
        downs++;
        fullTicks = 0;
        apply(Math.max(MIN_KBPS, cur * 60 / 100));
    }

    private void up() {
        ups++;
        apply(Math.min(ceiling(), cur + Math.max(200, cur * 15 / 100)));
    }

    private void apply(int kbps) {
        int v = Math.max(MIN_KBPS, Math.min(MAX_KBPS, (kbps / 100) * 100));
        if (v == cur) return;
        Log.i("DshScreen", "[adapt] " + cur + " -> " + v + " kbps (ups=" + ups + " downs=" + downs + ")");
        cur = v;
        if (sink != null) sink.retune(v);
    }
}
