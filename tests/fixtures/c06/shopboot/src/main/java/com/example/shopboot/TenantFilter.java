package com.example.shopboot;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import org.slf4j.MDC;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

/** Carries the tenant from the X-Tenant header into the logging context. */
@Component
public class TenantFilter extends OncePerRequestFilter {
    static final String TENANT_KEY = "tenant_id";
    static final String TENANT_HEADER = "X-Tenant";

    @Override
    protected void doFilterInternal(
            HttpServletRequest request, HttpServletResponse response, FilterChain chain)
            throws ServletException, IOException {
        String tenant = request.getHeader(TENANT_HEADER);
        MDC.put(TENANT_KEY, tenant == null || tenant.isBlank() ? "t" : tenant);
        try {
            chain.doFilter(request, response);
        } finally {
            MDC.remove(TENANT_KEY);
        }
    }
}
