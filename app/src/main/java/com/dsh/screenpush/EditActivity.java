package com.dsh.screenpush;

import android.app.Activity;
import android.content.Context;
import android.os.Bundle;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

/** 目标编辑页 */
public class EditActivity extends Activity {
    private static final int[] RES_VALUES = {720, 1080, 1440};
    private static final int[] FPS_VALUES = {60, 30, 25, 24, 15};

    private Prefs.Target t;
    private EditText etName, etUrl, etBitrate;
    private Ui.Seg segOrient, segRes, segFps, segAudio, segSource, segAuto, segAdapt;
    private boolean isNew;

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        Context c = this;
        String id = getIntent().getStringExtra("id");
        isNew = id == null || id.isEmpty();
        t = new Prefs.Target();
        if (!isNew) {
            for (Prefs.Target x : Prefs.targets(c)) if (x.id.equals(id)) t = x.copy();
        } else {
            t.id = String.valueOf(System.currentTimeMillis());
            t.name = "新目标";
            t.url = "rtmp://192.168.0.213:1935/cam";
            t.res = 1080; t.fps = 30; t.bitrate = 8000;
            t.audio = Prefs.AUDIO_INTERNAL; t.orient = Prefs.ORIENT_PORTRAIT;
        }

        LinearLayout root = Ui.col(c);
        root.setBackgroundColor(Ui.BG);

        int p = Ui.dp(c, 16);

        LinearLayout head = Ui.row(c);
        head.setPadding(p, Ui.dp(c, 18), p, Ui.dp(c, 8));
        TextView back = Ui.tv(c, "‹ 返回", 15f, Ui.SUB);
        back.setPadding(0, Ui.dp(c, 4), Ui.dp(c, 8), Ui.dp(c, 4));
        back.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { finish(); }
        });
        head.addView(back);
        TextView title = Ui.tv(c, isNew ? "新建目标" : "编辑目标", 16f, Ui.TXT);
        title.setTypeface(null, android.graphics.Typeface.BOLD);
        head.addView(title, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
        TextView save = Ui.tv(c, "保存", 15f, Ui.GREEN);
        save.setTypeface(null, android.graphics.Typeface.BOLD);
        save.setPadding(Ui.dp(c, 8), Ui.dp(c, 4), 0, Ui.dp(c, 4));
        save.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { doSave(); }
        });
        head.addView(save);
        root.addView(head);

        ScrollView sv = new ScrollView(c);
        sv.setLayoutParams(new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));
        LinearLayout body = Ui.col(c);
        body.setPadding(p, Ui.dp(c, 6), p, Ui.dp(c, 28));
        sv.addView(body);
        root.addView(sv);

        // 名称
        body.addView(label(c, "名称"));
        etName = input(c, t.name, false);
        body.addView(etName);

        // 地址
        body.addView(label(c, "推流地址"));
        etUrl = input(c, t.url, false);
        etUrl.setTypeface(android.graphics.Typeface.MONOSPACE);
        etUrl.setTextSize(12f);
        body.addView(etUrl);

        // 视频源
        body.addView(label(c, "视频源"));
        segSource = new Ui.Seg(c, new String[]{"屏幕", "后置摄像头", "前置摄像头"}, t.source, null);
        body.addView(segSource, blockLp(c));
        TextView hintSrc = Ui.tv(c, "屏幕 = 推手机画面；后置/前置 = 推摄像头，主页会出现预览",
                10.5f, Ui.DIM);
        LinearLayout.LayoutParams lpH0 = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        lpH0.topMargin = Ui.dp(c, 5);
        body.addView(hintSrc, lpH0);

        // 码率控制
        body.addView(label(c, "码率控制"));
        segAdapt = new Ui.Seg(c, new String[]{"手动", "自适应"}, t.adaptive ? 1 : 0, null);
        body.addView(segAdapt, blockLp(c));
        TextView hintAdapt = Ui.tv(c,
                "自适应从下面设定值的 60% 起跑，跑顺了每 20 秒往上加 15%，一断线就砍回来并记住这个坎；范围 2–16M",
                10.5f, Ui.DIM);
        LinearLayout.LayoutParams lpHAdapt = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        lpHAdapt.topMargin = Ui.dp(c, 5);
        body.addView(hintAdapt, lpHAdapt);

        // 方向
        body.addView(label(c, "画面方向"));
        segOrient = new Ui.Seg(c, new String[]{"竖屏 9:16", "横屏 16:9", "跟随屏幕"}, t.orient, null);
        body.addView(segOrient, blockLp(c));
        TextView hintOrient = Ui.tv(c, "竖屏/横屏决定输出画面比例；跟随屏幕按手机当前方向走", 10.5f, Ui.DIM);
        LinearLayout.LayoutParams lpH1 = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        lpH1.topMargin = Ui.dp(c, 5);
        body.addView(hintOrient, lpH1);

        // 分辨率
        body.addView(label(c, "分辨率（短边）"));
        int resIdx = indexOf(RES_VALUES, t.res);
        segRes = new Ui.Seg(c, new String[]{"720p", "1080p", "1440p"}, resIdx,
                new Ui.Seg.OnPick() {
                    @Override public void onPick(int index) { applyFpsCaps(); }
                });
        body.addView(segRes, blockLp(c));

        // 帧率
        body.addView(label(c, "帧率"));
        segFps = new Ui.Seg(c, new String[]{"60", "30", "25", "24", "15"},
                indexOf(FPS_VALUES, t.fps), null);
        body.addView(segFps, blockLp(c));

        applyResCaps();
        applyFpsCaps();

        TextView hintCaps = Ui.tv(c,
                "灰色档位是这台手机的屏幕或 H.264 编码器吃不下。码率参考：720p 4–8M，1080p 8–16M",
                10.5f, Ui.DIM);
        LinearLayout.LayoutParams lpCaps = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        lpCaps.topMargin = Ui.dp(c, 6);
        body.addView(hintCaps, lpCaps);

        // 码率
        body.addView(label(c, "码率（kbps）"));
        etBitrate = input(c, String.valueOf(t.bitrate), true);
        body.addView(etBitrate);
        int[][] quick = {{4000, 6000, 8000}, {12000, 16000, 20000}};
        for (int[] line : quick) {
            LinearLayout rowq = Ui.row(c);
            LinearLayout.LayoutParams lpRow = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
            lpRow.topMargin = Ui.dp(c, 5);
            rowq.setLayoutParams(lpRow);
            for (int q : line) {
                final int val = q;
                TextView chip = Ui.tv(c, String.valueOf(q), 12f, Ui.SUB);
                chip.setBackground(Ui.round(Ui.FIELD, Ui.dp(c, 9)));
                chip.setPadding(Ui.dp(c, 12), Ui.dp(c, 6), Ui.dp(c, 12), Ui.dp(c, 6));
                chip.setOnClickListener(new View.OnClickListener() {
                    @Override public void onClick(View v) { etBitrate.setText(String.valueOf(val)); }
                });
                LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                        LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT);
                lp.rightMargin = Ui.dp(c, 8);
                rowq.addView(chip, lp);
            }
            body.addView(rowq);
        }

        // 音频
        body.addView(label(c, "音频"));
        segAudio = new Ui.Seg(c, new String[]{"内部声音", "麦克风", "静音"}, t.audio, null);
        body.addView(segAudio, blockLp(c));
        TextView hintAudio = Ui.tv(c, "内部声音 = 手机里正在放的声音（需录屏授权允许音频）", 10.5f, Ui.DIM);
        body.addView(hintAudio);

        // 开机自启
        body.addView(label(c, "开机自启"));
        segAuto = new Ui.Seg(c, new String[]{"关", "开 · 开机自动推流"}, t.autoStart ? 1 : 0, null);
        body.addView(segAuto, blockLp(c));
        TextView hintBoot = Ui.tv(c,
                "摄像头源开机后可全自动起流；屏幕源受系统录屏授权限制，开机后仍要点一次「立即开始」",
                10.5f, Ui.DIM);
        LinearLayout.LayoutParams lpHb = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        lpHb.topMargin = Ui.dp(c, 5);
        body.addView(hintBoot, lpHb);

        if (!isNew) {
            TextView del = Ui.tv(c, "删除这个目标", 12.5f, Ui.RED);
            del.setGravity(Gravity.CENTER);
            LinearLayout.LayoutParams lpDel = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
            lpDel.topMargin = Ui.dp(c, 22);
            del.setLayoutParams(lpDel);
            del.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View v) { confirmDelete(); }
            });
            body.addView(del);
        }

        setContentView(root);
    }

    /** 屏幕短边决定实际编码尺寸（res 是短边像素） */
    /** 屏幕真实像素（不含状态栏/导航栏），横屏时窗口 metrics 会小一截，不能用 */
    private int[] realSize() {
        android.util.DisplayMetrics m = new android.util.DisplayMetrics();
        ((android.view.WindowManager) getSystemService(android.content.Context.WINDOW_SERVICE))
                .getDefaultDisplay().getRealMetrics(m);
        return new int[]{m.widthPixels, m.heightPixels};
    }

    private int[] frameSize(int res) {
        int[] rs = realSize();
        int shortSide = Math.max(1, Math.min(rs[0], rs[1]));
        int longSide = Math.max(rs[0], rs[1]);
        int w = res;
        int h = (int) Math.round((double) res * longSide / shortSide);
        return new int[]{w - (w % 2), h - (h % 2)};
    }

    /** 屏幕短边 + 编码器能力决定哪些分辨率可选 */
    private void applyResCaps() {
        if (segRes == null) return;
        int[] rs = realSize();
        int shortSide = Math.min(rs[0], rs[1]);
        boolean[] dis = new boolean[RES_VALUES.length];
        for (int i = 0; i < RES_VALUES.length; i++) {
            int[] wh = frameSize(RES_VALUES[i]);
            boolean sup = Capabilities.supportsSize(wh[0], wh[1]);
            android.util.Log.i("DshScreen", "[caps] res=" + RES_VALUES[i] + " wh=" + wh[0] + "x" + wh[1]
                    + " shortSide=" + shortSide + " sup=" + sup);
            dis[i] = RES_VALUES[i] > shortSide || !sup;
        }
        if (dis[segRes.getIndex()]) {
            for (int i = RES_VALUES.length - 1; i >= 0; i--) {
                if (!dis[i]) { segRes.setIndex(i, false); break; }
            }
        }
        segRes.setDisabled(dis);
    }

    /** 帧率可选性跟着分辨率跑 */
    private void applyFpsCaps() {
        if (segFps == null || segRes == null) return;
        int[] wh = frameSize(RES_VALUES[segRes.getIndex()]);
        int top = Capabilities.maxFps(wh[0], wh[1]);
        boolean[] dis = new boolean[FPS_VALUES.length];
        for (int i = 0; i < FPS_VALUES.length; i++) {
            dis[i] = FPS_VALUES[i] > top;
        }
        if (dis[segFps.getIndex()]) {
            for (int i = 0; i < FPS_VALUES.length; i++) {
                if (!dis[i]) { segFps.setIndex(i, false); break; }
            }
        }
        segFps.setDisabled(dis);
    }

    private LinearLayout.LayoutParams blockLp(Context c) {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        lp.topMargin = Ui.dp(c, 2);
        return lp;
    }

    private TextView label(Context c, String s) {
        TextView t = Ui.tv(c, s, 11.5f, Ui.SUB);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        lp.topMargin = Ui.dp(c, 16);
        lp.bottomMargin = Ui.dp(c, 7);
        t.setLayoutParams(lp);
        return t;
    }

    private EditText input(Context c, String value, boolean number) {
        EditText e = new EditText(c);
        e.setText(value);
        e.setTextSize(14f);
        e.setTextColor(Ui.TXT);
        e.setHintTextColor(Ui.DIM);
        e.setSingleLine(true);
        e.setBackground(Ui.round(Ui.FIELD, Ui.dp(c, 11)));
        int ph = Ui.dp(c, 12), pv = Ui.dp(c, 10);
        e.setPadding(ph, pv, ph, pv);
        if (number) e.setInputType(InputType.TYPE_CLASS_NUMBER);
        return e;
    }

    private int indexOf(int[] arr, int v) {
        for (int i = 0; i < arr.length; i++) if (arr[i] == v) return i;
        return 0;
    }

    private void doSave() {
        String name = etName.getText().toString().trim();
        String url = etUrl.getText().toString().trim();
        if (name.isEmpty()) name = "未命名";
        if (url.isEmpty()) {
            etUrl.setError("推流地址不能为空");
            return;
        }
        int br = 8000;
        try { br = Integer.parseInt(etBitrate.getText().toString().trim()); } catch (Exception ignored) { }
        if (br < 300) br = 300;
        if (br > 40000) br = 40000;

        t.name = name;
        t.url = url;
        t.orient = segOrient.getIndex();
        t.res = RES_VALUES[segRes.getIndex()];
        t.fps = FPS_VALUES[segFps.getIndex()];
        t.bitrate = br;
        t.audio = segAudio.getIndex();
        if (segSource != null) t.source = segSource.getIndex();
        if (segAuto != null) t.autoStart = segAuto.getIndex() == 1;
        if (segAdapt != null) t.adaptive = segAdapt.getIndex() == 1;
        // 全局只保留一个「开机自启」，避免开机时抢同一条流
        if (t.autoStart) {
            for (Prefs.Target x : Prefs.targets(this)) {
                if (!x.id.equals(t.id) && x.autoStart) {
                    x.autoStart = false;
                    Prefs.upsert(this, x);
                }
            }
        }
        Prefs.upsert(this, t);
        if (isNew || Prefs.currentId(this).isEmpty()) Prefs.setCurrentId(this, t.id);
        finish();
    }

    private void confirmDelete() {
        new android.app.AlertDialog.Builder(this)
                .setTitle("删除目标")
                .setMessage("删除「" + t.name + "」？")
                .setNegativeButton("取消", null)
                .setPositiveButton("删除", new android.content.DialogInterface.OnClickListener() {
                    @Override public void onClick(android.content.DialogInterface d, int w) {
                        Prefs.remove(EditActivity.this, t.id);
                        finish();
                    }
                })
                .show();
    }
}
