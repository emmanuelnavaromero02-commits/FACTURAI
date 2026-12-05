package com.facturai.app;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.DownloadManager;
import android.content.ClipData;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.provider.MediaStore;
import android.provider.OpenableColumns;
import android.util.Base64;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.JavascriptInterface;
import android.webkit.MimeTypeMap;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.ProgressBar;
import android.widget.Toast;

import androidx.core.app.ActivityCompat;
import androidx.core.content.ContextCompat;
import androidx.core.content.FileProvider;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;

public class MainActivity extends Activity {
    private static final String BASE_URL = "https://facturai.northcentralus.cloudapp.azure.com";
    private static final String HOST = "facturai.northcentralus.cloudapp.azure.com";
    private static final int REQ_FILE_CHOOSER = 1001;
    private static final int REQ_CAMERA_PERMISSION = 1002;
    private static final int MAX_SHARED_FILES = 4;
    private static final int MAX_SHARED_BYTES = 25 * 1024 * 1024;

    private WebView webView;
    private ProgressBar progressBar;
    private View offlineView;

    private ValueCallback<Uri[]> filePathCallback;
    private WebChromeClient.FileChooserParams pendingChooserParams;
    private Uri cameraPhotoUri;
    private final List<Uri> pendingSharedUris = new ArrayList<>();
    private boolean pageFailed = false;

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        webView = findViewById(R.id.webview);
        progressBar = findViewById(R.id.progress_bar);
        offlineView = findViewById(R.id.offline_view);
        Button retryButton = findViewById(R.id.retry_button);
        retryButton.setOnClickListener(v -> {
            pageFailed = false;
            offlineView.setVisibility(View.GONE);
            webView.setVisibility(View.VISIBLE);
            if (webView.getUrl() != null && webView.getUrl().startsWith(BASE_URL)) {
                webView.reload();
            } else {
                webView.loadUrl(BASE_URL);
            }
        });

        CookieManager cookies = CookieManager.getInstance();
        cookies.setAcceptCookie(true);
        cookies.setAcceptThirdPartyCookies(webView, true);

        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setAllowFileAccess(true);
        settings.setAllowContentAccess(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);

        webView.addJavascriptInterface(new DownloadBridge(), "FacturaiDownload");
        webView.setWebViewClient(new FacturaiWebViewClient());
        webView.setWebChromeClient(new FacturaiChromeClient());
        webView.setDownloadListener(new FacturaiDownloadListener());

        captureSharedIntent(getIntent());
        if (savedInstanceState != null) {
            webView.restoreState(savedInstanceState);
        } else {
            webView.loadUrl(BASE_URL);
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        captureSharedIntent(intent);
        deliverPendingSharedFiles();
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        webView.saveState(outState);
    }

    @Override
    protected void onPause() {
        super.onPause();
        CookieManager.getInstance().flush();
    }

    @Override
    protected void onStop() {
        super.onStop();
        CookieManager.getInstance().flush();
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
        } else {
            super.onBackPressed();
        }
    }

    private void captureSharedIntent(Intent intent) {
        if (intent == null) return;
        String action = intent.getAction();
        if (Intent.ACTION_SEND.equals(action)) {
            Uri uri = getParcelableExtraCompat(intent, Intent.EXTRA_STREAM);
            if (uri != null) {
                pendingSharedUris.clear();
                pendingSharedUris.add(uri);
            }
        } else if (Intent.ACTION_SEND_MULTIPLE.equals(action)) {
            ArrayList<Uri> uris = getParcelableArrayListExtraCompat(intent, Intent.EXTRA_STREAM);
            if (uris != null && !uris.isEmpty()) {
                pendingSharedUris.clear();
                for (int i = 0; i < Math.min(uris.size(), MAX_SHARED_FILES); i++) {
                    if (uris.get(i) != null) pendingSharedUris.add(uris.get(i));
                }
            }
        }
    }

    @SuppressWarnings({"deprecation", "unchecked"})
    private Uri getParcelableExtraCompat(Intent intent, String key) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            return intent.getParcelableExtra(key, Uri.class);
        }
        return intent.getParcelableExtra(key);
    }

    @SuppressWarnings({"deprecation", "unchecked"})
    private ArrayList<Uri> getParcelableArrayListExtraCompat(Intent intent, String key) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            return intent.getParcelableArrayListExtra(key, Uri.class);
        }
        return intent.getParcelableArrayListExtra(key);
    }

    private void deliverPendingSharedFiles() {
        if (pendingSharedUris.isEmpty() || webView == null) return;
        String currentUrl = webView.getUrl();
        if (currentUrl == null || !currentUrl.startsWith(BASE_URL) || currentUrl.contains("/_puerta")) {
            return;
        }
        List<Uri> batch = new ArrayList<>(pendingSharedUris);
        new Thread(() -> {
            JSONArray array = buildSharedJson(batch);
            if (array.length() == 0) return;
            String json = array.toString();
            runOnUiThread(() -> {
                String js = "(function(items){"
                        + "var input=document.getElementById('chat-files');"
                        + "if(!input)return false;"
                        + "var dt=new DataTransfer();"
                        + "for(var i=0;i<items.length;i++){"
                        + "var b=atob(items[i].b64);var u=new Uint8Array(b.length);"
                        + "for(var j=0;j<b.length;j++)u[j]=b.charCodeAt(j);"
                        + "dt.items.add(new File([u],items[i].name,{type:items[i].type}));}"
                        + "if(location.hash&&location.hash!=='#chat')location.hash='#chat';"
                        + "input.files=dt.files;"
                        + "input.dispatchEvent(new Event('change',{bubbles:true}));"
                        + "return true;})(" + json + ");";
                webView.evaluateJavascript(js, value -> {
                    if ("true".equals(value)) {
                        pendingSharedUris.clear();
                        Toast.makeText(MainActivity.this, "Ticket listo en el chat", Toast.LENGTH_SHORT).show();
                    }
                });
            });
        }).start();
    }

    private JSONArray buildSharedJson(List<Uri> uris) {
        JSONArray array = new JSONArray();
        ContentResolver resolver = getContentResolver();
        for (int i = 0; i < Math.min(uris.size(), MAX_SHARED_FILES); i++) {
            Uri uri = uris.get(i);
            try (InputStream in = resolver.openInputStream(uri)) {
                if (in == null) continue;
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                byte[] buf = new byte[16384];
                int n;
                int total = 0;
                boolean tooLarge = false;
                while ((n = in.read(buf)) != -1) {
                    total += n;
                    if (total > MAX_SHARED_BYTES) {
                        tooLarge = true;
                        break;
                    }
                    out.write(buf, 0, n);
                }
                if (tooLarge || total == 0) continue;
                String mime = resolver.getType(uri);
                if (mime == null || mime.isEmpty()) mime = "image/jpeg";
                String name = resolveFileName(resolver, uri, mime, i);
                JSONObject obj = new JSONObject();
                obj.put("name", name);
                obj.put("type", mime);
                obj.put("b64", Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP));
                array.put(obj);
            } catch (Exception ignored) {
            }
        }
        return array;
    }

    private String resolveFileName(ContentResolver resolver, Uri uri, String mime, int index) {
        String name = null;
        try (Cursor cursor = resolver.query(uri, new String[]{OpenableColumns.DISPLAY_NAME}, null, null, null)) {
            if (cursor != null && cursor.moveToFirst()) {
                int col = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                if (col >= 0) name = cursor.getString(col);
            }
        } catch (Exception ignored) {
        }
        if (name == null || name.trim().isEmpty()) {
            String ext = MimeTypeMap.getSingleton().getExtensionFromMimeType(mime);
            if (ext == null || ext.isEmpty()) ext = "pdf".equalsIgnoreCase(mime) || mime.endsWith("pdf") ? "pdf" : "jpg";
            name = "ticket_" + (index + 1) + "." + ext;
        }
        return name.replaceAll("[^A-Za-z0-9._-]", "_");
    }

    private boolean wantsCamera(WebChromeClient.FileChooserParams params) {
        if (params == null) return true;
        if (params.isCaptureEnabled()) return true;
        String[] types = params.getAcceptTypes();
        if (types == null || types.length == 0) return true;
        for (String type : types) {
            if (type == null || type.isEmpty() || type.contains("image") || type.contains("*/*")) {
                return true;
            }
        }
        return false;
    }

    private void openFileChooser(WebChromeClient.FileChooserParams params) {
        cameraPhotoUri = null;
        Intent cameraIntent = null;
        if (wantsCamera(params) && ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
            cameraIntent = buildCameraIntent();
        }

        if (params != null && params.isCaptureEnabled() && cameraIntent != null) {
            try {
                startActivityForResult(cameraIntent, REQ_FILE_CHOOSER);
                return;
            } catch (Exception ignored) {
            }
        }

        Intent contentIntent = new Intent(Intent.ACTION_GET_CONTENT);
        contentIntent.addCategory(Intent.CATEGORY_OPENABLE);
        contentIntent.setType("*/*");
        String[] accept = params != null ? params.getAcceptTypes() : null;
        List<String> mimes = new ArrayList<>();
        if (accept != null) {
            for (String item : accept) {
                if (item == null) continue;
                String trimmed = item.trim();
                if (trimmed.contains("/")) {
                    mimes.add(trimmed);
                } else if (trimmed.startsWith(".")) {
                    String extMime = MimeTypeMap.getSingleton().getMimeTypeFromExtension(trimmed.substring(1));
                    if (extMime != null) mimes.add(extMime);
                }
            }
        }
        if (mimes.isEmpty()) {
            mimes.add("image/*");
            mimes.add("application/pdf");
        }
        contentIntent.putExtra(Intent.EXTRA_MIME_TYPES, mimes.toArray(new String[0]));
        if (params != null && params.getMode() == WebChromeClient.FileChooserParams.MODE_OPEN_MULTIPLE) {
            contentIntent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
        }

        Intent chooser = Intent.createChooser(contentIntent, "Seleccionar archivo o tomar foto");
        if (cameraIntent != null) {
            chooser.putExtra(Intent.EXTRA_INITIAL_INTENTS, new Intent[]{cameraIntent});
        }
        try {
            startActivityForResult(chooser, REQ_FILE_CHOOSER);
        } catch (Exception e) {
            clearFileCallback(null);
            Toast.makeText(this, "No se pudo abrir el selector de archivos", Toast.LENGTH_SHORT).show();
        }
    }

    private Intent buildCameraIntent() {
        Intent takePicture = new Intent(MediaStore.ACTION_IMAGE_CAPTURE);
        if (takePicture.resolveActivity(getPackageManager()) == null) {
            return null;
        }
        try {
            File dir = new File(getCacheDir(), "camera");
            if (!dir.exists()) dir.mkdirs();
            String stamp = new SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(new Date());
            File photo = File.createTempFile("ticket_" + stamp + "_", ".jpg", dir);
            cameraPhotoUri = FileProvider.getUriForFile(this, getPackageName() + ".fileprovider", photo);
            takePicture.putExtra(MediaStore.EXTRA_OUTPUT, cameraPhotoUri);
            takePicture.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
            return takePicture;
        } catch (IOException e) {
            cameraPhotoUri = null;
            return null;
        }
    }

    private void clearFileCallback(Uri[] result) {
        if (filePathCallback != null) {
            filePathCallback.onReceiveValue(result);
            filePathCallback = null;
        }
        pendingChooserParams = null;
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQ_CAMERA_PERMISSION && filePathCallback != null) {
            openFileChooser(pendingChooserParams);
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != REQ_FILE_CHOOSER) return;
        if (resultCode != RESULT_OK) {
            clearFileCallback(null);
            return;
        }
        List<Uri> results = new ArrayList<>();
        if (data != null) {
            ClipData clip = data.getClipData();
            if (clip != null && clip.getItemCount() > 0) {
                for (int i = 0; i < clip.getItemCount(); i++) {
                    Uri u = clip.getItemAt(i).getUri();
                    if (u != null) results.add(u);
                }
            } else if (data.getData() != null) {
                results.add(data.getData());
            }
        }
        if (results.isEmpty() && cameraPhotoUri != null) {
            results.add(cameraPhotoUri);
        }
        clearFileCallback(results.isEmpty() ? null : results.toArray(new Uri[0]));
    }

    private class FacturaiWebViewClient extends WebViewClient {
        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            Uri uri = request.getUrl();
            if (uri == null) return false;
            String scheme = uri.getScheme();
            String host = uri.getHost();
            if ("https".equalsIgnoreCase(scheme) && HOST.equalsIgnoreCase(host)) {
                return false;
            }
            try {
                startActivity(new Intent(Intent.ACTION_VIEW, uri));
            } catch (Exception ignored) {
            }
            return true;
        }

        @Override
        public void onPageStarted(WebView view, String url, android.graphics.Bitmap favicon) {
            pageFailed = false;
            offlineView.setVisibility(View.GONE);
            webView.setVisibility(View.VISIBLE);
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            CookieManager.getInstance().flush();
            if (!pageFailed) {
                offlineView.setVisibility(View.GONE);
                webView.setVisibility(View.VISIBLE);
                deliverPendingSharedFiles();
            }
        }

        @Override
        public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
            if (request != null && request.isForMainFrame()) {
                pageFailed = true;
                webView.setVisibility(View.GONE);
                offlineView.setVisibility(View.VISIBLE);
            }
        }
    }

    private class FacturaiChromeClient extends WebChromeClient {
        @Override
        public void onProgressChanged(WebView view, int newProgress) {
            if (newProgress >= 100) {
                progressBar.setVisibility(View.GONE);
            } else {
                progressBar.setVisibility(View.VISIBLE);
                progressBar.setProgress(newProgress);
            }
        }

        @Override
        public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
            if (filePathCallback != null) {
                filePathCallback.onReceiveValue(null);
            }
            filePathCallback = callback;
            pendingChooserParams = params;
            if (wantsCamera(params) && ContextCompat.checkSelfPermission(MainActivity.this, Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
                ActivityCompat.requestPermissions(MainActivity.this, new String[]{Manifest.permission.CAMERA}, REQ_CAMERA_PERMISSION);
                return true;
            }
            openFileChooser(params);
            return true;
        }
    }

    private class FacturaiDownloadListener implements DownloadListener {
        @Override
        public void onDownloadStart(String url, String userAgent, String contentDisposition, String mimeType, long contentLength) {
            String filename = URLUtil.guessFileName(url, contentDisposition, mimeType);
            if (url != null && url.startsWith("blob:")) {
                String safeName = JSONObject.quote(filename);
                String safeMime = JSONObject.quote(mimeType != null ? mimeType : "application/octet-stream");
                String js = "fetch(" + JSONObject.quote(url) + ").then(r=>r.blob()).then(b=>{var rd=new FileReader();"
                        + "rd.onloadend=()=>{var d=rd.result||'';var i=d.indexOf(',');"
                        + "if(i>=0)window.FacturaiDownload.saveBase64(d.slice(i+1)," + safeName + "," + safeMime + ");};"
                        + "rd.readAsDataURL(b);}).catch(()=>{});";
                webView.evaluateJavascript(js, null);
                return;
            }
            try {
                DownloadManager.Request req = new DownloadManager.Request(Uri.parse(url));
                String cookie = CookieManager.getInstance().getCookie(url);
                if (cookie != null) req.addRequestHeader("Cookie", cookie);
                if (userAgent != null) req.addRequestHeader("User-Agent", userAgent);
                if (mimeType != null && !mimeType.isEmpty()) req.setMimeType(mimeType);
                req.setTitle(filename);
                req.setDescription("Descargando desde FACTURAI");
                req.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
                req.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, filename);
                DownloadManager dm = (DownloadManager) getSystemService(DOWNLOAD_SERVICE);
                if (dm != null) {
                    dm.enqueue(req);
                    Toast.makeText(MainActivity.this, "Descargando " + filename, Toast.LENGTH_SHORT).show();
                }
            } catch (Exception e) {
                Toast.makeText(MainActivity.this, "No se pudo descargar " + filename, Toast.LENGTH_SHORT).show();
            }
        }
    }

    private class DownloadBridge {
        @JavascriptInterface
        public void saveBase64(String b64, String filename, String mimeType) {
            byte[] data = Base64.decode(b64, Base64.DEFAULT);
            String cleanName = filename.replaceAll("[^A-Za-z0-9._-]", "_");
            try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    ContentValues values = new ContentValues();
                    values.put(MediaStore.Downloads.DISPLAY_NAME, cleanName);
                    values.put(MediaStore.Downloads.MIME_TYPE, mimeType);
                    values.put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS);
                    Uri item = getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
                    if (item != null) {
                        try (OutputStream out = getContentResolver().openOutputStream(item)) {
                            if (out != null) out.write(data);
                        }
                    }
                } else {
                    File dir = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS);
                    if (!dir.exists()) dir.mkdirs();
                    try (FileOutputStream out = new FileOutputStream(new File(dir, cleanName))) {
                        out.write(data);
                    }
                }
                runOnUiThread(() -> Toast.makeText(MainActivity.this, "Guardado en Descargas: " + cleanName, Toast.LENGTH_SHORT).show());
            } catch (Exception ignored) {
            }
        }
    }
}
