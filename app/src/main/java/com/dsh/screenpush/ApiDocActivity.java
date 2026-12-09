package com.dsh.screenpush;

import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.os.Bundle;
import android.view.Gravity;
import android.view.View;
import android.webkit.WebView;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

/** 应用内接口文档页：渲染 assets/api.md（与 /doc 同一份源） */
public class ApiDocActivity extends Activity {

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        setContentView(build());
    }

    private View build() {
        LinearLayout root = Ui.col(this);
        root.setBackgroundColor(Ui.BG);
        int pad = Ui.dp(this, 18);
        root.setPadding(pad, Ui.dp(this, 14), pad, 0);

        // 顶部：返回 + 标题
        LinearLayout head = Ui.row(this);
        TextView back = Ui.tv(this, "‹ 返回", 15f, Ui.GREEN);
        back.setPadding(0, Ui.dp(this, 6), Ui.dp(this, 14), Ui.dp(this, 6));
        back.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { finish(); }
        });
        head.addView(back);

        LinearLayout titles = Ui.col(this);
        TextView t1 = Ui.tv(this, "接口文档", 18f, Ui.TXT);
        t1.setTypeface(null, android.graphics.Typeface.BOLD);
        TextView t2 = Ui.tv(this, "API v" + ApiServer.VERSION + " · 无鉴权", 12f, Ui.SUB);
        titles.addView(t1);
        titles.addView(t2);
        head.addView(titles);
        root.addView(head);

        // 地址条
        final String base = "http://" + ApiServer.localIp() + ":" + ApiServer.PORT;
        LinearLayout addr = Ui.row(this);
        addr.setBackground(Ui.round(Ui.CARD, Ui.dp(this, 12), Ui.LINE, 1));
        addr.setPadding(Ui.dp(this, 12), Ui.dp(this, 10), Ui.dp(this, 12), Ui.dp(this, 10));
        LinearLayout.LayoutParams alp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        alp.topMargin = Ui.dp(this, 12);
        addr.setLayoutParams(alp);
        TextView ip = Ui.tv(this, ApiServer.isRunning() ? base : "接口未启动（" + ApiServer.statusLine() + "）",
                13.5f, ApiServer.isRunning() ? Ui.GREEN : Ui.RED);
        ip.setLayoutParams(new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
        addr.addView(ip);
        TextView copy = Ui.tv(this, "复制", 12.5f, Ui.SUB);
        copy.setGravity(Gravity.CENTER);
        copy.setBackground(Ui.round(Ui.FIELD, Ui.dp(this, 8)));
        copy.setPadding(Ui.dp(this, 12), Ui.dp(this, 6), Ui.dp(this, 12), Ui.dp(this, 6));
        copy.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                try {
                    ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
                    cm.setPrimaryClip(ClipData.newPlainText("base", base));
                    Toast.makeText(ApiDocActivity.this, "已复制 " + base, Toast.LENGTH_SHORT).show();
                } catch (Throwable ignored) { }
            }
        });
        addr.addView(copy);
        root.addView(addr);

        // 文档正文
        WebView wv = new WebView(this);
        wv.setBackgroundColor(0xFF0F1116);
        wv.getSettings().setJavaScriptEnabled(false);
        wv.getSettings().setDefaultTextEncodingName("utf-8");
        LinearLayout.LayoutParams wlp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f);
        wlp.topMargin = Ui.dp(this, 12);
        wv.setLayoutParams(wlp);
        String md = readAsset("api.md");
        wv.loadDataWithBaseURL(base, DocRender.toHtml("接口文档", md, base), "text/html", "utf-8", null);
        root.addView(wv);

        return root;
    }

    private String readAsset(String name) {
        try {
            java.io.InputStream is = getAssets().open(name);
            java.io.ByteArrayOutputStream bo = new java.io.ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = is.read(buf)) > 0) bo.write(buf, 0, n);
            is.close();
            return new String(bo.toByteArray(), "UTF-8");
        } catch (Throwable t) {
            return "# 文档缺失\n\nassets/" + name + " 读取失败：" + t;
        }
    }
}
