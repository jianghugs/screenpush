package com.dsh.screenpush;

/**
 * 极简 Markdown → HTML（覆盖文档用到的语法：标题/列表/代码块/行内代码/加粗/分隔线/段落）。
 * 目的：assets/api.md 作为唯一文档源，App 内文档页和 /doc 渲染同一份内容。
 */
public class DocRender {

    public static String toHtml(String title, String md, String baseUrl) {
        return "<!doctype html><html><head><meta charset='utf-8'>"
                + "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                + "<title>" + esc(title) + "</title><style>"
                + "body{font:15px/1.75 -apple-system,'PingFang SC','Microsoft YaHei',system-ui;"
                + "background:#0f1116;color:#e6e8ee;margin:0;padding:22px 18px 60px}"
                + "h1{font-size:21px;color:#3DDC97;margin:0 0 6px}"
                + "h2{font-size:17px;margin:26px 0 8px;border-left:3px solid #3DDC97;padding-left:9px}"
                + "h3{font-size:15px;color:#b9c2d0;margin:18px 0 6px}"
                + "p{margin:8px 0;color:#c8d0dc}"
                + "code{background:#1b1f27;color:#8ee6b8;padding:1px 5px;border-radius:4px;font-size:13px;"
                + "font-family:ui-monospace,Menlo,Consolas,monospace}"
                + "pre{background:#151922;border:1px solid #232936;border-radius:8px;padding:12px 14px;overflow-x:auto}"
                + "pre code{background:none;color:#cfe6ff;padding:0;font-size:12.5px;line-height:1.6}"
                + "ul{margin:8px 0;padding-left:22px}li{margin:3px 0;color:#c8d0dc}"
                + "strong{color:#fff}hr{border:none;border-top:1px solid #232936;margin:22px 0}"
                + "a{color:#7fd7ff}.muted{color:#7c8698;font-size:13px}"
                + "</style></head><body>"
                + (baseUrl == null || baseUrl.isEmpty() ? "" : "<div class='muted'>" + esc(baseUrl) + "</div>")
                + render(md) + "</body></html>";
    }

    private static String render(String md) {
        if (md == null) return "";
        StringBuilder out = new StringBuilder();
        String[] lines = md.replace("\r\n", "\n").split("\n", -1);
        boolean inCode = false, inList = false;
        StringBuilder code = new StringBuilder();

        for (String line : lines) {
            if (line.trim().startsWith("```")) {
                if (!inCode) {
                    if (inList) { out.append("</ul>"); inList = false; }
                    inCode = true;
                    code.setLength(0);
                } else {
                    inCode = false;
                    out.append("<pre><code>").append(esc(code.toString().trim())).append("</code></pre>");
                }
                continue;
            }
            if (inCode) { code.append(line).append('\n'); continue; }

            if (line.trim().isEmpty()) {
                if (inList) { out.append("</ul>"); inList = false; }
                continue;
            }
            if (line.startsWith("### ")) {
                if (inList) { out.append("</ul>"); inList = false; }
                out.append("<h3>").append(inline(line.substring(4))).append("</h3>");
            } else if (line.startsWith("## ")) {
                if (inList) { out.append("</ul>"); inList = false; }
                out.append("<h2>").append(inline(line.substring(3))).append("</h2>");
            } else if (line.startsWith("# ")) {
                if (inList) { out.append("</ul>"); inList = false; }
                out.append("<h1>").append(inline(line.substring(2))).append("</h1>");
            } else if (line.trim().matches("^-{3,}$")) {
                if (inList) { out.append("</ul>"); inList = false; }
                out.append("<hr>");
            } else if (line.trim().startsWith("- ")) {
                if (!inList) { out.append("<ul>"); inList = true; }
                out.append("<li>").append(inline(line.trim().substring(2))).append("</li>");
            } else if (inList && line.startsWith("  ")) {
                out.append("<li style='list-style:none;margin-left:-14px'>")
                        .append(inline(line.trim())).append("</li>");
            } else {
                if (inList) { out.append("</ul>"); inList = false; }
                out.append("<p>").append(inline(line)).append("</p>");
            }
        }
        if (inCode && code.length() > 0) {
            out.append("<pre><code>").append(esc(code.toString().trim())).append("</code></pre>");
        }
        if (inList) out.append("</ul>");
        return out.toString();
    }

    private static String inline(String s) {
        String x = esc(s);
        x = x.replaceAll("`([^`]+)`", "<code>$1</code>");
        x = x.replaceAll("\\*\\*([^*]+)\\*\\*", "<strong>$1</strong>");
        return x;
    }

    private static String esc(String s) {
        if (s == null) return "";
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;");
    }
}
