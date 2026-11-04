package com.example.shopboot;

import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.classic.spi.IThrowableProxy;
import ch.qos.logback.classic.spi.StackTraceElementProxy;
import ch.qos.logback.core.AppenderBase;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.time.Instant;
import java.util.Map;

/**
 * Ships log events straight to Elasticsearch over REST. Direct on purpose:
 * no Logstash or Beats hop while the situational suite is small. Synchronous
 * POST with a short timeout keeps delivery deterministic for tests.
 */
public class EsShipperAppender extends AppenderBase<ILoggingEvent> {
    private static final ObjectMapper JSON = new ObjectMapper();

    private String esUrl = "";
    private String index = "";
    private HttpClient client;

    public void setEsUrl(String esUrl) {
        this.esUrl = esUrl == null ? "" : esUrl.trim();
    }

    public void setIndex(String index) {
        this.index = index == null ? "" : index.trim();
    }

    @Override
    public void start() {
        if (esUrl.isEmpty() || index.isEmpty()) {
            addWarn("EsShipperAppender not started: esUrl and index are required.");
            return;
        }
        client = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
        super.start();
    }

    @Override
    protected void append(ILoggingEvent event) {
        try {
            ObjectNode doc = JSON.createObjectNode();
            doc.put("@timestamp", Instant.ofEpochMilli(event.getTimeStamp()).toString());
            doc.put("level", event.getLevel().toString());
            doc.put("logger", event.getLoggerName());
            doc.put("thread", event.getThreadName());
            doc.put("message", event.getFormattedMessage());
            Map<String, String> mdc = event.getMDCPropertyMap();
            doc.put(TenantFilter.TENANT_KEY, mdc.getOrDefault(TenantFilter.TENANT_KEY, "t"));
            IThrowableProxy proxy = event.getThrowableProxy();
            if (proxy != null) {
                doc.put("exception", proxy.getClassName() + ": " + proxy.getMessage());
                StringBuilder stack = new StringBuilder();
                for (StackTraceElementProxy step : proxy.getStackTraceElementProxyArray()) {
                    stack.append(step.getSTEAsString()).append('\n');
                    if (stack.length() > 4000) {
                        break;
                    }
                }
                doc.put("stack_trace", stack.toString());
            }
            HttpRequest request =
                    HttpRequest.newBuilder()
                            .uri(URI.create(esUrl + "/" + index + "/_doc"))
                            .timeout(Duration.ofSeconds(5))
                            .header("Content-Type", "application/json")
                            .POST(HttpRequest.BodyPublishers.ofString(JSON.writeValueAsString(doc)))
                            .build();
            HttpResponse<String> response =
                    client.send(request, HttpResponse.BodyHandlers.ofString());
            if (response.statusCode() >= 300) {
                addWarn("EsShipperAppender rejected status=" + response.statusCode());
            }
        } catch (Exception e) {
            addWarn("EsShipperAppender send failed: " + e);
        }
    }
}
