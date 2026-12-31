package com.simpleinbox.app;

import android.content.ContentResolver;
import android.content.Intent;
import android.content.res.Configuration;
import android.database.Cursor;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.provider.OpenableColumns;
import android.util.Base64;
import android.webkit.WebView;
import androidx.core.view.WindowCompat;
import com.getcapacitor.BridgeActivity;
import com.getcapacitor.WebViewListener;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.ArrayDeque;
import java.util.Collections;
import java.util.Locale;
import java.util.Queue;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONException;
import org.json.JSONObject;

public class MainActivity extends BridgeActivity {
    private static final int MAX_FILE_BYTES = 10 * 1024 * 1024;
    private final ExecutorService shareReader = Executors.newSingleThreadExecutor();
    private final Queue<JSONObject> pendingShares = new ArrayDeque<>();
    private boolean created;
    private boolean pageLoaded;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        bridgeBuilder.addWebViewListener(new WebViewListener() {
            @Override
            public void onPageStarted(WebView webView) {
                pageLoaded = false;
            }

            @Override
            public void onPageLoaded(WebView webView) {
                pageLoaded = true;
                deliverShares();
            }
        });
        super.onCreate(savedInstanceState);
        updateStatusBarAppearance(getResources().getConfiguration());
        created = true;
        if (savedInstanceState == null) acceptShare(getIntent());
    }

    @Override
    public void onConfigurationChanged(Configuration newConfig) {
        super.onConfigurationChanged(newConfig);
        updateStatusBarAppearance(newConfig);
    }

    private void updateStatusBarAppearance(Configuration configuration) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.VANILLA_ICE_CREAM) {
            boolean nightMode = (configuration.uiMode & Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES;
            WindowCompat.getInsetsController(getWindow(), getWindow().getDecorView())
                .setAppearanceLightStatusBars(!nightMode);
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        if (created) acceptShare(intent);
    }

    @Override
    public void onDestroy() {
        shareReader.shutdownNow();
        super.onDestroy();
    }

    private void acceptShare(Intent intent) {
        if (intent == null || !Intent.ACTION_SEND.equals(intent.getAction())) return;
        shareReader.execute(() -> {
            JSONObject payload = readShare(intent);
            runOnUiThread(() -> {
                if (isDestroyed()) return;
                pendingShares.add(payload);
                deliverShares();
            });
        });
    }

    @SuppressWarnings("deprecation")
    private JSONObject readShare(Intent intent) {
        try {
            String type = intent.getType();
            if ("text/plain".equals(type)) {
                CharSequence text = intent.getCharSequenceExtra(Intent.EXTRA_TEXT);
                return new JSONObject().put("text", text == null ? "" : text.toString());
            }
            if (type == null || !(type.startsWith("image/") || "application/pdf".equals(type))) {
                return error("Share a link, image, or PDF.");
            }
            Uri uri = Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU
                ? intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri.class)
                : intent.getParcelableExtra(Intent.EXTRA_STREAM);
            if (uri == null || !ContentResolver.SCHEME_CONTENT.equals(uri.getScheme())
                || (getPackageName() + ".fileprovider").equals(uri.getAuthority())) {
                return error("Could not open the shared file.");
            }

            ContentResolver resolver = getContentResolver();
            String filename = null;
            try (Cursor cursor = resolver.query(uri, new String[] { OpenableColumns.DISPLAY_NAME }, null, null, null)) {
                if (cursor != null && cursor.moveToFirst()) filename = cursor.getString(0);
            }
            String resolvedType = resolver.getType(uri);
            if (resolvedType != null && !"application/octet-stream".equals(resolvedType)) type = resolvedType;
            String extension = switch (type) {
                case "image/png" -> ".png";
                case "image/jpeg" -> ".jpg";
                case "image/webp" -> ".webp";
                case "application/pdf" -> ".pdf";
                default -> null;
            };
            if (extension == null) return error("Share a PNG, JPG, WebP, or PDF file.");
            if (filename == null || filename.trim().isEmpty()) filename = "shared" + extension;
            String lowercase = filename.toLowerCase(Locale.ROOT);
            if (!lowercase.endsWith(extension) && !(".jpg".equals(extension) && lowercase.endsWith(".jpeg"))) {
                filename += extension;
            }

            try (InputStream stream = resolver.openInputStream(uri);
                 ByteArrayOutputStream bytes = new ByteArrayOutputStream()) {
                if (stream == null) return error("Could not open the shared file.");
                byte[] buffer = new byte[8192];
                int read;
                while ((read = stream.read(buffer)) != -1) {
                    if (bytes.size() + read > MAX_FILE_BYTES) return error("The shared file must be 10 MB or smaller.");
                    bytes.write(buffer, 0, read);
                }
                if (bytes.size() == 0) return error("The shared file is empty.");
                return new JSONObject()
                    .put("filename", filename)
                    .put("mimeType", type)
                    .put("base64", Base64.encodeToString(bytes.toByteArray(), Base64.NO_WRAP));
            }
        } catch (IOException | JSONException | RuntimeException exception) {
            return error("Could not read the shared item.");
        }
    }

    private static JSONObject error(String message) {
        return new JSONObject(Collections.singletonMap("error", message));
    }

    private void deliverShares() {
        if (!pageLoaded || bridge == null) return;
        WebView webView = bridge.getWebView();
        String origin = bridge.getLocalUrl();
        while (!pendingShares.isEmpty()) {
            String json = JSONObject.quote(pendingShares.remove().toString())
                .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029");
            webView.evaluateJavascript(
                "(() => { if (location.origin !== " + JSONObject.quote(origin) + ") return;"
                    + "const payload = JSON.parse(" + json + ");"
                    + "if (window.SimpleInboxShare) window.SimpleInboxShare.receive(payload);"
                    + "else (window.__SIMPLE_INBOX_PENDING_SHARE__ ||= []).push(payload); })()",
                null
            );
        }
    }
}
