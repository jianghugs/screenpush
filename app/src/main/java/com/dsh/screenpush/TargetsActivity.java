package com.dsh.screenpush;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.os.Bundle;
import android.view.Gravity;
import android.view.View;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.util.List;

/** 推流目标列表 */
public class TargetsActivity extends Activity {
    private LinearLayout list;

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        Context c = this;

        LinearLayout root = Ui.col(c);
        root.setBackgroundColor(Ui.BG);

        LinearLayout head = Ui.row(c);
        int p = Ui.dp(c, 16);
        head.setPadding(p, Ui.dp(c, 18), p, Ui.dp(c, 8));
        TextView back = Ui.tv(c, "‹ 返回", 15f, Ui.SUB);
        back.setPadding(0, Ui.dp(c, 4), Ui.dp(c, 8), Ui.dp(c, 4));
        back.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { finish(); }
        });
        head.addView(back);
        TextView title = Ui.tv(c, "推流目标", 16f, Ui.TXT);
        title.setTypeface(null, android.graphics.Typeface.BOLD);
        head.addView(title, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
        TextView add = Ui.tv(c, "+ 新建", 14f, Ui.GREEN);
        add.setPadding(Ui.dp(c, 8), Ui.dp(c, 4), 0, Ui.dp(c, 4));
        add.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                startActivity(new Intent(TargetsActivity.this, EditActivity.class));
            }
        });
        head.addView(add);
        root.addView(head);

        ScrollView sv = new ScrollView(c);
        sv.setLayoutParams(new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));
        list = Ui.col(c);
        list.setPadding(p, Ui.dp(c, 4), p, Ui.dp(c, 24));
        sv.addView(list);
        root.addView(sv);

        addDeviceFooter(root, c);
        setContentView(root);
    }

    /** 底部设备号（贴底，同 adb devices 里那串序列号） */
    private void addDeviceFooter(LinearLayout root, Context c) {
        int p = Ui.dp(c, 16);
        LinearLayout foot = Ui.row(c);
        foot.setGravity(Gravity.CENTER);
        foot.setPadding(p, Ui.dp(c, 6), p, Ui.dp(c, 16));
        TextView label = Ui.tv(c, "设备号 ", 10.5f, Ui.DIM);
        TextView sn = Ui.tv(c, Dev.serial(this), 10.5f, Ui.SUB);
        sn.setTypeface(android.graphics.Typeface.MONOSPACE);
        TextView model = Ui.tv(c, "  · " + Dev.model(), 10.5f, Ui.DIM);
        TextView copy = Ui.tv(c, "   复制", 10.5f, Ui.GREEN);
        copy.setPadding(Ui.dp(c, 6), Ui.dp(c, 4), Ui.dp(c, 6), Ui.dp(c, 4));
        copy.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                try {
                    android.content.ClipboardManager cm = (android.content.ClipboardManager)
                            getSystemService(CLIPBOARD_SERVICE);
                    cm.setPrimaryClip(android.content.ClipData.newPlainText("serial", Dev.serial(TargetsActivity.this)));
                    ((TextView) v).setText("   已复制");
                } catch (Throwable ignored) { }
            }
        });
        foot.addView(label);
        foot.addView(sn);
        foot.addView(model);
        foot.addView(copy);
        root.addView(foot);
    }

    @Override protected void onResume() {
        super.onResume();
        render();
    }

    private void render() {
        Context c = this;
        list.removeAllViews();
        List<Prefs.Target> all = Prefs.targets(c);
        String cur = Prefs.currentId(c);

        if (all.isEmpty()) {
            TextView empty = Ui.tv(c, "还没有目标，点右上「+ 新建」加一个", 13f, Ui.DIM);
            empty.setGravity(Gravity.CENTER);
            empty.setPadding(0, Ui.dp(c, 40), 0, 0);
            list.addView(empty);
            return;
        }

        for (final Prefs.Target t : all) {
            LinearLayout card = Ui.col(c);
            card.setBackground(Ui.round(Ui.CARD, Ui.dp(c, 14)));
            int cp = Ui.dp(c, 14);
            card.setPadding(cp, cp, cp, cp);
            LinearLayout.LayoutParams lpCard = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
            lpCard.bottomMargin = Ui.dp(c, 10);
            card.setLayoutParams(lpCard);

            LinearLayout r1 = Ui.row(c);
            TextView name = Ui.tv(c, t.name, 16f, Ui.TXT);
            name.setTypeface(null, android.graphics.Typeface.BOLD);
            r1.addView(name, new LinearLayout.LayoutParams(0,
                    LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
            if (t.id.equals(cur)) {
                TextView ok = Ui.tv(c, "✓ 当前", 12f, Ui.GREEN);
                r1.addView(ok);
            }
            card.addView(r1);

            TextView url = Ui.tv(c, t.url, 11f, Ui.DIM);
            url.setTypeface(android.graphics.Typeface.MONOSPACE);
            LinearLayout.LayoutParams lpUrl = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
            lpUrl.topMargin = Ui.dp(c, 6);
            card.addView(url, lpUrl);

            TextView meta = Ui.tv(c, t.orientText() + " · " + t.metaLine(), 11f, Ui.DIM);
            LinearLayout.LayoutParams lpMeta = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
            lpMeta.topMargin = Ui.dp(c, 3);
            card.addView(meta, lpMeta);

            LinearLayout r2 = Ui.row(c);
            LinearLayout.LayoutParams lpR2 = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
            lpR2.topMargin = Ui.dp(c, 10);
            r2.setLayoutParams(lpR2);

            TextView edit = Ui.tv(c, "编辑", 12f, Ui.SUB);
            edit.setBackground(Ui.round(Ui.FIELD, Ui.dp(c, 9)));
            edit.setPadding(Ui.dp(c, 14), Ui.dp(c, 6), Ui.dp(c, 14), Ui.dp(c, 6));
            edit.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View v) {
                    Intent i = new Intent(TargetsActivity.this, EditActivity.class);
                    i.putExtra("id", t.id);
                    startActivity(i);
                }
            });
            r2.addView(edit);

            TextView del = Ui.tv(c, "删除", 12f, Ui.RED);
            del.setPadding(Ui.dp(c, 16), Ui.dp(c, 6), Ui.dp(c, 6), Ui.dp(c, 6));
            del.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View v) { confirmDelete(t); }
            });
            LinearLayout.LayoutParams lpDel = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT);
            lpDel.leftMargin = Ui.dp(c, 10);
            r2.addView(del, lpDel);

            card.addView(r2);

            card.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View v) {
                    Prefs.setCurrentId(TargetsActivity.this, t.id);
                    finish();
                }
            });
            list.addView(card);
        }
    }

    private void confirmDelete(final Prefs.Target t) {
        new android.app.AlertDialog.Builder(this)
                .setTitle("删除目标")
                .setMessage("删除「" + t.name + "」？")
                .setNegativeButton("取消", null)
                .setPositiveButton("删除", new android.content.DialogInterface.OnClickListener() {
                    @Override public void onClick(android.content.DialogInterface d, int w) {
                        Prefs.remove(TargetsActivity.this, t.id);
                        render();
                    }
                })
                .show();
    }
}
