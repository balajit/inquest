"""Java boundary tests: Spring plus MicroProfile declarations. Synthetic fixtures only."""

from __future__ import annotations

from inquest.code_intel.java.boundary import extract_java_boundary

_SPRING = """package com.example.shop;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration
public class ShopConfig {
  @Value("${client.def.browseRestClient.endpoint:}")
  private String browseEndpoint;

  @Value("${cache.size:100}")
  private int cacheSize;

  @Bean(name = "browseRestClient")
  public Object browseRestClient() {
    return null;
  }

  @Bean
  public Object unnamedBean() {
    return null;
  }
}
"""

_MICROPROFILE = """package com.example.offer;

import org.eclipse.microprofile.rest.client.inject.RegisterRestClient;

import javax.ws.rs.POST;
import javax.ws.rs.Path;

@RegisterRestClient(configKey="browse-endpoint")
public interface BrowseServiceRestClient {

  @POST
  @Path("/getOfferDetails")
  Object getOfferDetails(String authorization);
}
"""

_FEIGN = """package com.example.catalog;

import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.GetMapping;

@FeignClient(name = "pricing", url = "${pricing.url:}")
public interface PricingClient {

  @GetMapping("/price")
  Object price();
}
"""


def test_value_bindings_keep_key_and_default() -> None:
    """@Value placeholders split into key plus optional inline default."""
    result = extract_java_boundary("ShopConfig.java", _SPRING)
    values = {binding.key: binding for binding in result.bindings if binding.kind == "value"}
    assert values["client.def.browseRestClient.endpoint"].default is None
    assert values["cache.size"].default == "100"
    assert values["cache.size"].owner == "com.example.shop.ShopConfig#cacheSize"


def test_bean_bindings_default_to_method_name() -> None:
    """Named @Bean uses its name; bare @Bean falls back to the method name."""
    result = extract_java_boundary("ShopConfig.java", _SPRING)
    beans = {bean.name: bean for bean in result.beans}
    assert set(beans) == {"browseRestClient", "unnamedBean"}
    assert beans["browseRestClient"].owner.endswith("#browseRestClient")
    assert beans["browseRestClient"].return_type == "Object"


def test_microprofile_client_collects_paths() -> None:
    """@RegisterRestClient binds its config key and gathers @Path segments."""
    result = extract_java_boundary("BrowseServiceRestClient.java", _MICROPROFILE)
    (client,) = result.clients
    assert client.kind == "microprofile"
    assert client.config_key == "browse-endpoint"
    assert client.paths == ("/getOfferDetails",)
    assert client.name == "com.example.offer.BrowseServiceRestClient"


def test_feign_client_collects_mappings() -> None:
    """@FeignClient binds name plus URL; Spring mappings become paths."""
    result = extract_java_boundary("PricingClient.java", _FEIGN)
    (client,) = result.clients
    assert client.kind == "feign"
    assert client.service == "pricing"
    assert client.config_key == "${pricing.url:}"
    assert client.paths == ("/price",)


def test_errored_declarations_are_skipped() -> None:
    """Broken declarations drop; clean ones survive."""
    result = extract_java_boundary(
        "Broken.java",
        'public class Broken {\n  @Value("${a}")\n  private String ok;\n  def broken(:\n}\n',
    )
    keys = [binding.key for binding in result.bindings]
    assert "a" in keys


def test_types_carry_supertypes_fields_and_calls() -> None:
    """Supertypes, field types, and receiver calls extract with owners."""
    text = """package com.example.shop;

public class BrowseHandler extends ServiceHandler implements Closeable {
  private BrowseServiceRestClient browseRestClient;

  public void run() {
    browseRestClient.exchange("/presentOffers");
    this.browseRestClient.getForString("/x");
  }
}
"""
    result = extract_java_boundary("BrowseHandler.java", text)
    (decl,) = result.types
    assert decl.qualified == "com.example.shop.BrowseHandler"
    assert decl.supertypes == ("ServiceHandler", "Closeable")
    (field,) = result.fields
    assert field.owner == "com.example.shop.BrowseHandler"
    assert field.name == "browseRestClient"
    assert field.type_name == "BrowseServiceRestClient"
    assert {(call.receiver, call.method) for call in result.calls} == {
        ("browseRestClient", "exchange"),
        ("browseRestClient", "getForString"),
    }
    assert all(call.owner.endswith("#run") for call in result.calls)


def test_bean_records_return_type_and_param_bindings() -> None:
    """@Bean methods record return types; endpoint @Values land on the method."""
    text = """package com.example.shop;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;

public class ShopConfig {
  @Bean(name = "browseRestClient")
  public Object browseRestClient(
      @Value("${client.def.browseRestClient.endpoint:}") String endpoint) {
    return null;
  }
}
"""
    result = extract_java_boundary("ShopConfig.java", text)
    (bean,) = result.beans
    assert bean.name == "browseRestClient"
    assert bean.return_type == "Object"
    endpoint = [b for b in result.bindings if b.kind == "value"]
    assert [(b.key, b.default, b.owner) for b in endpoint] == [
        (
            "client.def.browseRestClient.endpoint",
            None,
            "com.example.shop.ShopConfig#browseRestClient",
        )
    ]


def test_fallback_extracts_without_tree_sitter() -> None:
    """Regex fallback recovers bindings, clients, and supertypes with provenance."""
    from inquest.code_intel.java.boundary import extract_java_boundary_fallback

    text = """package com.example.shop;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.eclipse.microprofile.rest.client.inject.RegisterRestClient;

@Configuration
public class ShopConfig extends BaseConfig {
  @Value("${client.def.browseRestClient.endpoint:}")
  private String browseEndpoint;

  @Bean(name = "browseRestClient")
  public Object browseRestClient(
      @Value("${client.def.browseRestClient.endpoint:}") String endpoint) {
    return null;
  }
}

@RegisterRestClient(configKey="catalog-endpoint")
public interface CatalogServiceRestClient {
  @POST
  @Path("/getOfferDetails")
  Object getOfferDetails(String authorization);
}
"""
    result = extract_java_boundary_fallback("ShopConfig.java", text)
    assert all(b.source == "fallback" for b in result.bindings)
    assert all(c.source == "fallback" for c in result.clients)
    assert all(t.source == "fallback" for t in result.types)
    values = {b.key: b for b in result.bindings if b.kind == "value"}
    assert values["client.def.browseRestClient.endpoint"].default is None
    assert values["client.def.browseRestClient.endpoint"].owner.endswith("#browseRestClient")
    assert [b.name for b in result.beans] == ["browseRestClient"]
    (client,) = result.clients
    assert client.config_key == "catalog-endpoint"
    assert client.paths == ("/getOfferDetails",)
    (decl,) = [t for t in result.types if t.qualified.endswith("ShopConfig")]
    assert decl.supertypes == ("BaseConfig",)
    assert result.fields == ()
    assert result.calls == ()


def test_repeated_parses_survive_in_one_process() -> None:
    """Reusing one Parser segfaulted after dozens of parses (exit 139, no traceback)."""
    first = extract_java_boundary("BrowseService.java", _MICROPROFILE)
    for _ in range(60):
        assert extract_java_boundary("BrowseService.java", _MICROPROFILE) == first


def test_fallback_never_raises_on_garbage() -> None:
    """Unparseable input degrades to empty, never raises."""
    from inquest.code_intel.java.boundary import extract_java_boundary_fallback

    result = extract_java_boundary_fallback("Broken.java", "\x00\xff not java ((((")
    assert result.bindings == ()
    assert result.clients == ()


def test_constructor_params_record_value_and_qualifier() -> None:
    """Constructor @Value and @Qualifier params bind without any @Bean present."""
    text = """package com.example.shop;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.beans.factory.annotation.Qualifier;
public class ShopService {
  public ShopService(
      @Value("${client.def.endpoint:}") String endpoint,
      @Qualifier("browseRestClient") Object client) {
  }
}
"""
    result = extract_java_boundary("ShopService.java", text)
    kinds = {(binding.kind, binding.key) for binding in result.bindings}
    assert ("value", "client.def.endpoint") in kinds
    assert ("qualifier", "browseRestClient") in kinds


def test_rest_controller_composes_base_and_method_paths() -> None:
    """Class @RequestMapping joins each method mapping; methods recorded."""
    text = """package com.example.shop;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
@RestController
@RequestMapping("/api")
public class BrowseController {
  @GetMapping("/items")
  public Object list() {
    return null;
  }
  @PostMapping(path = "/items")
  public Object create() {
    return null;
  }
}
"""
    result = extract_java_boundary("BrowseController.java", text)
    assert result.clients == ()
    (server,) = result.servers
    assert server.owner == "com.example.shop.BrowseController"
    assert server.paths == ("/api/items",)
    assert server.http_methods == ("GET", "POST")


def test_jax_rs_controller_composes_class_and_method_paths() -> None:
    """Class @Path joins method @Paths; :var params meet {var} templates."""
    text = """package com.example.shop;
import jakarta.ws.rs.Path;
import jakarta.ws.rs.GET;
@Path("/v1")
public class StatusResource {
  @GET
  @Path("/orders/:id")
  public Object status() {
    return null;
  }
}
"""
    result = extract_java_boundary("StatusResource.java", text)
    (server,) = result.servers
    assert server.paths == ("/v1/orders/{id}",)
    assert server.http_methods == ("GET",)


def test_mapping_without_controller_marker_is_ignored() -> None:
    """A bare @RequestMapping on a plain class exposes nothing."""
    text = """package com.example.shop;
import org.springframework.web.bind.annotation.RequestMapping;
public class Helper {
  @RequestMapping("/internal")
  public Object run() {
    return null;
  }
}
"""
    assert extract_java_boundary("Helper.java", text).servers == ()


def test_multi_value_mapping_records_every_path() -> None:
    """Spring maps every listed path, so the extractor records each."""
    text = """package com.example.shop;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.bind.annotation.GetMapping;
@RestController
public class MultiController {
  @GetMapping({"/a", "/b"})
  public Object run() {
    return null;
  }
}
"""
    result = extract_java_boundary("MultiController.java", text)
    (server,) = result.servers
    assert server.paths == ("/a", "/b")


def test_fallback_controller_parity() -> None:
    """Fallback composes controller bases without tree-sitter."""
    from inquest.code_intel.java.boundary import extract_java_boundary_fallback

    text = """package com.example.shop;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.GetMapping;
@RestController
@RequestMapping("/api")
public class BrowseController {
  @GetMapping("/items")
  public Object list() {
    return null;
  }
}
"""
    result = extract_java_boundary_fallback("BrowseController.java", text)
    (server,) = result.servers
    assert server.owner == "com.example.shop.BrowseController"
    assert server.paths == ("/api/items",)
    assert server.http_methods == ("GET",)
    assert server.source == "fallback"


def test_soap_actions_record_namespace_and_local_part() -> None:
    """Each @PayloadRoot method is one action; versions live in namespaces."""
    text = """package com.example.shop;
import org.springframework.ws.server.endpoint.annotation.Endpoint;
import org.springframework.ws.server.endpoint.annotation.PayloadRoot;
@Endpoint
public class OrderEndpoint {
  @PayloadRoot(namespace = "http://shop.example.com/v2", localPart = "getOrder")
  public Object getOrder() {
    return null;
  }
  @PayloadRoot(namespace = "http://shop.example.com/v3", localPart = "getOrder")
  public Object getOrderV3() {
    return null;
  }
}
"""
    result = extract_java_boundary("OrderEndpoint.java", text)
    assert [(action.namespace, action.local_part) for action in result.soap_actions] == [
        ("http://shop.example.com/v2", "getOrder"),
        ("http://shop.example.com/v3", "getOrder"),
    ]
    assert all(action.owner == "com.example.shop.OrderEndpoint" for action in result.soap_actions)


def test_payload_root_without_endpoint_marker_still_counts() -> None:
    """The method annotation alone identifies a SOAP endpoint."""
    text = """package com.example.shop;
import org.springframework.ws.server.endpoint.annotation.PayloadRoot;
public class PlainMapper {
  @PayloadRoot(namespace = "http://shop.example.com/v1", localPart = "ping")
  public Object ping() {
    return null;
  }
}
"""
    result = extract_java_boundary("PlainMapper.java", text)
    (action,) = result.soap_actions
    assert (action.namespace, action.local_part) == ("http://shop.example.com/v1", "ping")


def test_fallback_soap_parity() -> None:
    """Fallback reads @PayloadRoot in either arg order."""
    from inquest.code_intel.java.boundary import extract_java_boundary_fallback

    text = """package com.example.shop;
import org.springframework.ws.server.endpoint.annotation.Endpoint;
import org.springframework.ws.server.endpoint.annotation.PayloadRoot;
@Endpoint
public class OrderEndpoint {
  @PayloadRoot(namespace = "http://shop.example.com/v2", localPart = "getOrder")
  public Object get() {
    return null;
  }
  @PayloadRoot(localPart = "cancelOrder", namespace = "http://shop.example.com/v2")
  public Object cancel() {
    return null;
  }
}
"""
    result = extract_java_boundary_fallback("OrderEndpoint.java", text)
    assert [(action.namespace, action.local_part) for action in result.soap_actions] == [
        ("http://shop.example.com/v2", "getOrder"),
        ("http://shop.example.com/v2", "cancelOrder"),
    ]
    assert all(action.source == "fallback" for action in result.soap_actions)


def test_first_arg_literal_recorded_on_call() -> None:
    """String-literal first args ride along; variables stay empty."""
    text = """package com.example.shop;
import org.springframework.web.client.RestTemplate;
public class ShopService {
  private RestTemplate restTemplate;
  public Object run(String url) {
    restTemplate.exchange("https://api.example.com/v1/orders", null);
    restTemplate.getForObject(url, Object.class);
    return null;
  }
}
"""
    result = extract_java_boundary("ShopService.java", text)
    by_method = {call.method: call for call in result.calls}
    assert by_method["exchange"].first_arg == "https://api.example.com/v1/orders"
    assert by_method["getForObject"].first_arg is None


def test_client_interface_is_never_a_server() -> None:
    """A @RegisterRestClient interface yields clients, not server mappings."""
    text = """package com.example.shop;
import org.eclipse.microprofile.rest.client.inject.RegisterRestClient;
import jakarta.ws.rs.GET;
import jakarta.ws.rs.Path;
@RegisterRestClient(configKey="browse-endpoint")
@Path("/shop")
public interface BrowseClient {
  @GET
  @Path("/items")
  Object list();
}
"""
    result = extract_java_boundary("BrowseClient.java", text)
    assert len(result.clients) == 1
    assert result.clients[0].paths == ("/shop/items",)
    assert result.servers == ()


_SWAGGER_CONTROLLER = """package com.example.shop;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestMethod;
import org.springframework.web.bind.annotation.GetMapping;
import io.swagger.annotations.Api;
import io.swagger.annotations.ApiOperation;
@RestController
@RequestMapping("/api")
@Api(value = "Shop Service", produces = "application/json")
public class ShopController {
  @ApiOperation(nickname = "/browse", value = "Browse")
  @GetMapping("/browse")
  public Object browse() {
    return null;
  }
  @ApiOperation(nickname = "/admin", value = "Admin", hidden = true)
  @GetMapping("/admin")
  public Object admin() {
    return null;
  }
}
"""


def _swagger_parity(text: str, filename: str, *, paths_equal: bool = True):
    """Tree and fallback agree on paths plus Swagger evidence.

    Constant-valued mappings are the documented exception: the tree emits
    the constant name as a segment while the fallback emits nothing, a
    pre-existing divergence this change keeps. Those fixtures pass
    paths_equal=False and assert each side's paths plus shared evidence.
    """
    from inquest.code_intel.java.boundary import extract_java_boundary_fallback

    tree = extract_java_boundary(filename, text).servers
    fallback = extract_java_boundary_fallback(filename, text).servers
    assert len(tree) == len(fallback) == 1
    (tree_server,) = tree
    (fallback_server,) = fallback
    if paths_equal:
        assert fallback_server.paths == tree_server.paths
    assert fallback_server.operation_nicknames == tree_server.operation_nicknames
    assert fallback_server.nickname_paths == tree_server.nickname_paths
    assert fallback_server.operation_labels == tree_server.operation_labels
    assert fallback_server.hidden_paths == tree_server.hidden_paths
    return tree_server, fallback_server


def test_swagger_operation_records_nickname_labels_and_hidden() -> None:
    """Springfox nicknames, labels, and hidden flags land on the server."""
    tree_server, _ = _swagger_parity(_SWAGGER_CONTROLLER, "ShopController.java")
    server = tree_server
    assert server.paths == ("/api/browse", "/api/admin")
    assert server.operation_nicknames == ("/api/admin", "/api/browse")
    assert server.nickname_paths == ()
    assert server.operation_labels == ("Admin", "Browse", "Shop Service")
    assert server.hidden_paths == ("/api/admin",)


def test_microprofile_operation_hidden_is_evidence_only() -> None:
    """MP @Operation(hidden=true) flags the path without hiding the server."""
    text = """package com.example.shop;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.eclipse.microprofile.openapi.annotations.Operation;
@RestController
@RequestMapping("/api")
public class StatusResource {
  @GetMapping("/orders")
  @Operation(hidden = true)
  public Object orders() {
    return null;
  }
  @GetMapping("/health")
  public Object health() {
    return null;
  }
}
"""
    server, _ = _swagger_parity(text, "StatusResource.java")
    assert server.paths == ("/api/orders", "/api/health")
    assert server.hidden_paths == ("/api/orders",)
    assert server.operation_nicknames == ()


def test_springdoc_hidden_is_evidence_only() -> None:
    """springdoc @Hidden flags the path without hiding the server."""
    text = """package com.example.shop;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.GetMapping;
import io.swagger.v3.oas.annotations.Hidden;
@RestController
@RequestMapping("/api")
public class AdminController {
  @Hidden
  @GetMapping("/admin")
  public Object admin() {
    return null;
  }
  @GetMapping("/health")
  public Object health() {
    return null;
  }
}
"""
    server, _ = _swagger_parity(text, "AdminController.java")
    assert server.paths == ("/api/admin", "/api/health")
    assert server.hidden_paths == ("/api/admin",)


def test_nickname_rescues_constant_mapping() -> None:
    """A path-like nickname supplies a constant-valued mapping, additively."""
    text = """package com.example.shop;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestMethod;
import org.springframework.web.bind.annotation.GetMapping;
import io.swagger.annotations.ApiOperation;
@RestController
@RequestMapping("/api")
public class OrderController {
  @GetMapping("/health")
  public Object health() {
    return null;
  }
  @ApiOperation(nickname = "/orders", value = "Orders")
  @RequestMapping(value = ORDER_PATH, method = RequestMethod.POST)
  public Object orders() {
    return null;
  }
}
"""
    tree_server, fallback_server = _swagger_parity(text, "OrderController.java", paths_equal=False)
    assert tree_server.paths == ("/api/health", "/api/ORDER_PATH", "/api/orders")
    assert fallback_server.paths == ("/api/health", "/api/orders")
    assert "/api/orders" in tree_server.paths
    assert "/api/orders" in fallback_server.paths
    assert tree_server.nickname_paths == ("/api/orders",)
    assert tree_server.operation_labels == ("Orders",)


def test_bare_nickname_never_supplies() -> None:
    """A slash-free nickname names the operation; it never invents a path."""
    text = """package com.example.shop;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestMethod;
import org.springframework.web.bind.annotation.GetMapping;
import io.swagger.annotations.ApiOperation;
@RestController
@RequestMapping("/api")
public class OrderController {
  @GetMapping("/health")
  public Object health() {
    return null;
  }
  @ApiOperation(nickname = "orders", value = "Orders")
  @RequestMapping(value = ORDER_PATH, method = RequestMethod.POST)
  public Object orders() {
    return null;
  }
}
"""
    tree_server, fallback_server = _swagger_parity(text, "OrderController.java", paths_equal=False)
    assert tree_server.paths == ("/api/health", "/api/ORDER_PATH")
    assert fallback_server.paths == ("/api/health",)
    assert tree_server.operation_nicknames == ()
    assert tree_server.nickname_paths == ()
    assert tree_server.operation_labels == ("Orders",)


def test_swagger_without_marker_creates_no_server() -> None:
    """Swagger annotations alone never promote a plain class to a server."""
    text = """package com.example.shop;
import io.swagger.annotations.ApiOperation;
public class Helper {
  @ApiOperation(nickname = "/internal", value = "Internal")
  public Object run() {
    return null;
  }
}
"""
    assert extract_java_boundary("Helper.java", text).servers == ()
