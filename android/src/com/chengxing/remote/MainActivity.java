package com.chengxing.remote;

import android.app.Activity;
import android.content.Intent;
import android.content.pm.ActivityInfo;
import android.content.res.Configuration;
import android.net.Uri;
import android.os.Bundle;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebChromeClient.FileChooserParams;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;

public class MainActivity extends Activity {

    // 界面和素材都打进 APK，装到任何手机都能直接打开、能换壁纸；
    // 只有真正控制电脑的那几个按钮才需要连回电脑。
    private static final String URL = "file:///android_asset/index.html";
    private static final int BG = 0xFF111418;
    /** 转完第一圈再翻屏 */
    private static final int FLIP_DELAY_MS = 500;

    private WebView web;
    private View offline;
    private RotateIcon rotIcon;
    private ValueCallback<Uri[]> fileCallback;
    private static final int REQ_FILE = 1001;

    private final Runnable flipTask = new Runnable() {
        @Override
        public void run() {
            RotateIcon.markResumePending();
            toggleOrientation();
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(BG);

        web = new WebView(this);
        web.setBackgroundColor(BG);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setCacheMode(WebSettings.LOAD_NO_CACHE);
        // WebView 里没有 navigator.vibrate，震动只能走原生桥
        web.addJavascriptInterface(new Object() {
            @android.webkit.JavascriptInterface
            public void buzz(int ms) {
                try {
                    android.os.Vibrator vb = (android.os.Vibrator)
                            getSystemService(android.content.Context.VIBRATOR_SERVICE);
                    if (vb == null || !vb.hasVibrator()) return;
                    // 音量滑块要每 1% 震一下，这里不能把时长抬太高，否则会堆成一片
                    int d = Math.max(ms, 8);
                    if (android.os.Build.VERSION.SDK_INT >= 26) {
                        vb.vibrate(android.os.VibrationEffect.createOneShot(d, 255));
                    } else {
                        vb.vibrate(d);
                    }
                } catch (Throwable t) {}
            }
        }, "AndroidBridge");
        // 本地页面要能请求电脑上的遥控服务，必须放开 file:// 的跨域限制
        s.setAllowFileAccess(true);
        s.setAllowContentAccess(true);
        s.setAllowFileAccessFromFileURLs(true);
        s.setAllowUniversalAccessFromFileURLs(true);
        s.setDomStorageEnabled(true);

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                return false;
            }

            @Override
            public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
                if (r != null && r.isForMainFrame()) {
                    showOffline();
                }
            }
        });

        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> cb,
                                             FileChooserParams params) {
                if (fileCallback != null) {
                    fileCallback.onReceiveValue(null);
                }
                fileCallback = cb;
                try {
                    Intent i = new Intent(Intent.ACTION_GET_CONTENT);
                    i.addCategory(Intent.CATEGORY_OPENABLE);
                    i.setType("image/*");
                    startActivityForResult(Intent.createChooser(i, "选一张图片"), REQ_FILE);
                    return true;
                } catch (Exception e) {
                    fileCallback = null;
                    return false;
                }
            }
        });

        offline = buildOffline();

        root.addView(web, new FrameLayout.LayoutParams(-1, -1));
        root.addView(offline, new FrameLayout.LayoutParams(-1, -1));
        offline.setVisibility(View.GONE);

        rotIcon = buildRotateButton();
        FrameLayout.LayoutParams lpRot = new FrameLayout.LayoutParams(dp(46), dp(46));
        lpRot.gravity = Gravity.TOP | Gravity.END;
        lpRot.topMargin = dp(4);
        lpRot.rightMargin = dp(19);
        root.addView(rotIcon, lpRot);

        setContentView(root);
        goFullscreen();

        // 调试用：am start ... --es orient landscape / portrait
        String orient = getIntent() == null ? null : getIntent().getStringExtra("orient");
        if ("landscape".equals(orient)) {
            setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE);
        } else if ("portrait".equals(orient)) {
            setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_PORTRAIT);
        }

        web.loadUrl(URL);
        maybeResumeSpin();
    }

    @Override
    public void onConfigurationChanged(Configuration cfg) {
        super.onConfigurationChanged(cfg);
        maybeResumeSpin();
    }

    @Override
    protected void onActivityResult(int req, int res, Intent data) {
        if (req == REQ_FILE) {
            Uri[] out = null;
            if (res == RESULT_OK && data != null && data.getData() != null) {
                out = new Uri[]{data.getData()};
            }
            if (fileCallback != null) {
                fileCallback.onReceiveValue(out);
                fileCallback = null;
            }
            return;
        }
        super.onActivityResult(req, res, data);
    }

    /** 翻屏期间转的那半圈屏幕上看不见，等界面稳了再补上 */
    private void maybeResumeSpin() {
        if (!RotateIcon.consumeResumePending() || rotIcon == null) return;
        rotIcon.post(new Runnable() {
            @Override
            public void run() {
                rotIcon.spinSecondHalf();
            }
        });
    }

    /** 把状态栏和底部手势条都藏起来，界面铺满整块屏幕 */
    private void goFullscreen() {
        try {
            // 允许内容铺到刘海 / 挖孔区域，否则顶部会留一条黑边
            if (android.os.Build.VERSION.SDK_INT >= 28) {
                android.view.WindowManager.LayoutParams lp = getWindow().getAttributes();
                lp.layoutInDisplayCutoutMode =
                        android.view.WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES;
                getWindow().setAttributes(lp);
            }
            if (android.os.Build.VERSION.SDK_INT >= 30) {
                getWindow().setDecorFitsSystemWindows(false);
                android.view.WindowInsetsController c = getWindow().getInsetsController();
                if (c != null) {
                    c.hide(android.view.WindowInsets.Type.statusBars()
                            | android.view.WindowInsets.Type.navigationBars());
                    c.setSystemBarsBehavior(
                            android.view.WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
                }
            }
            View decor = getWindow().getDecorView();
            decor.setSystemUiVisibility(
                    View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                            | View.SYSTEM_UI_FLAG_FULLSCREEN
                            | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                            | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                            | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                            | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
        } catch (Throwable t) {
            // 个别机型不支持，保持默认即可
        }
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) {
            goFullscreen();
        }
    }

    private int dp(int v) {
        return (int) (v * getResources().getDisplayMetrics().density + 0.5f);
    }

    private boolean isLandscape() {
        return getResources().getConfiguration().orientation == Configuration.ORIENTATION_LANDSCAPE;
    }

    private void toggleOrientation() {
        setRequestedOrientation(isLandscape()
                ? ActivityInfo.SCREEN_ORIENTATION_PORTRAIT
                : ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE);
    }

    private RotateIcon buildRotateButton() {
        final RotateIcon icon = new RotateIcon(this);
        icon.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                v.removeCallbacks(flipTask);
                icon.spinFirstHalf();
                v.postDelayed(flipTask, FLIP_DELAY_MS);
            }
        });
        return icon;
    }

    private void showOffline() {
        if (offline != null) offline.setVisibility(View.VISIBLE);
    }

    private void retry() {
        if (offline != null) offline.setVisibility(View.GONE);
        web.loadUrl(URL);
    }

    /** 盖在 WebView 上面的一层，用原生控件搭，不碰 WebView 自己的地址 */
    private View buildOffline() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.CENTER);
        box.setBackgroundColor(BG);

        TextView title = new TextView(this);
        title.setText("连不上电脑");
        title.setTextColor(0xFFE8ECEF);
        title.setTextSize(20);
        title.setGravity(Gravity.CENTER);

        TextView hint = new TextView(this);
        hint.setText("数据线插好了吗\n等两三秒再点下面这个");
        hint.setTextColor(0xFF8B96A0);
        hint.setTextSize(15);
        hint.setGravity(Gravity.CENTER);
        hint.setLineSpacing(0, 1.6f);

        Button btn = new Button(this);
        btn.setText("重试");
        btn.setTextSize(17);
        btn.setAllCaps(false);
        btn.setTextColor(0xFFE8ECEF);
        btn.setBackgroundColor(0xFF1A1F25);
        btn.setPadding(90, 30, 90, 30);
        btn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                retry();
            }
        });

        LinearLayout.LayoutParams lpTitle = new LinearLayout.LayoutParams(-2, -2);
        LinearLayout.LayoutParams lpHint = new LinearLayout.LayoutParams(-2, -2);
        lpHint.topMargin = 10;
        LinearLayout.LayoutParams lpBtn = new LinearLayout.LayoutParams(-2, -2);
        lpBtn.topMargin = 60;

        box.addView(title, lpTitle);
        box.addView(hint, lpHint);
        box.addView(btn, lpBtn);
        return box;
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_BACK) {
            // 页面里还有上一屏就退回去，退到底了才真的退出
            if (web != null && web.canGoBack()) {
                web.goBack();
            } else {
                finish();
            }
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) {
            web.goBack();
        } else {
            super.onBackPressed();
        }
    }
}
