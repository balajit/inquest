"""Registry assembly tests: client edges, resolution, onboarding. Synthetic only."""

from __future__ import annotations

import pytest

from inquest.code_intel.java.boundary import (
    BeanDecl,
    RestClientDecl,
    ServerMapping,
    extract_java_boundary,
)
from inquest.code_intel.python.boundary import extract_python_boundary
from inquest.registry.assembly import (
    connection_from_bean,
    connection_from_client,
    connections_for_boundary,
    connections_for_corpus,
    connections_for_python_calls,
    connections_via_paths,
    onboard_repository,
    project_inventory,
    resolve_connections,
)


def _client() -> RestClientDecl:
    return RestClientDecl(
        name="com.example.offer.BrowseServiceRestClient",
        config_key="browse-endpoint",
        kind="microprofile",
        paths=("/getOfferDetails",),
        line=17,
        path="BrowseServiceRestClient.java",
    )


def test_client_edge_starts_unresolved() -> None:
    """Declared clients become logical-only edges with config evidence."""
    edge = connection_from_client(_client(), "shop/offers")
    assert edge.to_logical == "browse"
    assert edge.status == "UNRESOLVED"
    assert edge.paths == ("/getOfferDetails",)
    assert edge.evidence["config_key"] == "browse-endpoint"


def test_bean_edge_uses_endpoint_key() -> None:
    """Bean clients resolve their logical name from the endpoint key."""
    bean = BeanDecl(
        name="browseRestClient",
        return_type="RestClient",
        owner="com.example.C#browseRestClient",
        line=1,
        path="C.java",
    )
    edge = connection_from_bean(bean, "client.def.browseRestClient.endpoint", "shop/browse")
    assert edge.via == "bean:browseRestClient"
    assert edge.to_logical == "browse"
    assert edge.status == "UNRESOLVED"


def test_bean_name_condenses_compounds() -> None:
    """Multi-word bean names compound; matching ignores case."""
    bean = BeanDecl(
        name="offerPackageServiceRestClient",
        return_type="RestClient",
        owner="com.example.C#m",
        line=1,
        path="C.java",
    )
    edge = connection_from_bean(bean, "k.endpoint", "shop/x")
    assert edge.to_logical == "offerpackage"
    (resolved,) = resolve_connections((edge,), {"OfferPackage": "shop/offers"})
    assert resolved.status == "RESOLVED"
    assert resolved.reason == "target:shop/offers"


def test_resolve_maps_logical_to_repo() -> None:
    """Known targets resolve; unknown names stay unresolved with reasons."""
    edges = resolve_connections(
        (connection_from_client(_client(), "shop/offers"),),
        {"browse": "shop/browse"},
    )
    (edge,) = edges
    assert edge.status == "RESOLVED"
    assert edge.reason == "target:shop/browse"


def test_onboard_validates_summary_words() -> None:
    """Overlong summaries refuse at onboarding, never truncate silently."""
    with pytest.raises(ValueError, match="exceeds 50 words"):
        onboard_repository("t", "shop/x", "x", ("x-service",), ("x",), "word " * 51, ())


def test_onboard_accepts_blank_summary() -> None:
    """Blank summaries are allowed; the router abstains on empty curated text."""
    details = onboard_repository("t", "shop/x", "x", ("x-service",), ("x",), "", ())
    assert details.summary == ""


def test_onboard_stamps_and_projects_inventory() -> None:
    """Onboarding stamps both digests and projects the router snapshot."""
    details = onboard_repository(
        "t",
        "shop/checkout",
        "checkout",
        ("checkout-handler",),
        ("checkout",),
        "Takes payment for orders.",
        (),
        owns=("orders",),
    )
    entries, digest = project_inventory((details,))
    assert len(digest) == 16
    (entry,) = entries
    assert entry.repo_root == "shop/checkout"
    assert entry.summary == "Takes payment for orders."
    assert details.inventory_digest == digest


def test_feign_prefers_declared_service_over_url() -> None:
    """Feign name is the logical id; placeholder URLs never become the target."""
    edge = connection_from_client(
        RestClientDecl(
            name="com.example.catalog.PricingClient",
            config_key="${pricing.url:}",
            service="pricing",
            kind="feign",
            line=1,
            path="PricingClient.java",
        ),
        "shop/catalog",
    )
    assert edge.to_logical == "pricing"
    assert edge.status == "UNRESOLVED"
    (resolved,) = resolve_connections((edge,), {"pricing": "shop/pricing"})
    assert resolved.status == "RESOLVED"


def test_placeholder_key_unwraps_to_inner_name() -> None:
    """${...} config keys resolve on the inner key, not the wrapper."""
    edge = connection_from_client(
        RestClientDecl(
            name="com.example.offer.BrowseClient",
            config_key="${browse-endpoint:}",
            kind="microprofile",
            line=1,
            path="BrowseClient.java",
        ),
        "shop/offers",
    )
    assert edge.to_logical == "browse"
    (resolved,) = resolve_connections((edge,), {"browse": "shop/browse"})
    assert resolved.status == "RESOLVED"


def test_connections_for_boundary_joins_bean_endpoint_evidence() -> None:
    """One file yields client plus bean edges with the bean's endpoint key attached."""
    result = extract_java_boundary(
        "ShopConfig.java",
        """package com.example.shop;
import org.springframework.context.annotation.Bean;
import org.springframework.beans.factory.annotation.Value;
public class ShopConfig {
  @Bean(name = "browseRestClient")
  public Object browseRestClient(@Value("${client.def.endpoint:}") String endpoint) {
    return null;
  }
}
""",
    )
    edges = connections_for_boundary(result, "shop/checkout")
    assert len(edges) == 1
    (edge,) = edges
    assert edge.to_logical == "browse"
    assert edge.evidence["endpoint_key"] == "client.def.endpoint"


def test_onboard_normalizes_repo_root_and_rejects_blanks() -> None:
    """Trailing slashes collapse; blank service entries refuse."""
    details = onboard_repository("t", "shop/checkout/", "checkout", ("x",), ("x",), "Hi.")
    assert details.repo_root == "shop/checkout"
    with pytest.raises(ValueError, match="blank entry"):
        onboard_repository("t", "shop/x", "x", (" ",), ("x",), "Hi.")


_CLIENT_FILE = """package com.example.shop;
import org.eclipse.microprofile.rest.client.inject.RegisterRestClient;
@RegisterRestClient(configKey="browse-endpoint")
public interface BrowseClient {
  Object presentOffers(String authorization);
}
"""

_CONFIG_FILE = """package com.example.shop;
import org.springframework.context.annotation.Bean;
import org.springframework.beans.factory.annotation.Value;
public class ShopConfig {
  @Bean(name = "browseRestClient")
  public BrowseClient browseRestClient(
      @Value("${client.def.browseRestClient.endpoint:}") String endpoint) {
    return null;
  }
}
"""


def test_corpus_join_matches_client_to_bean_by_return_type() -> None:
    """A client interface resolves to its factory bean across files, evidence only."""
    files = (
        ("BrowseClient.java", extract_java_boundary("BrowseClient.java", _CLIENT_FILE)),
        ("ShopConfig.java", extract_java_boundary("ShopConfig.java", _CONFIG_FILE)),
    )
    (client_edge, bean_edge) = connections_for_corpus(files, "shop/checkout")
    assert client_edge.via == "rest-client:com.example.shop.BrowseClient"
    assert client_edge.status == "UNRESOLVED"
    assert client_edge.reason == "logical-only"
    assert client_edge.evidence["matched_bean"] == "browseRestClient"
    assert client_edge.evidence["endpoint_key"] == "client.def.browseRestClient.endpoint"
    assert "matched_bean" not in bean_edge.evidence


def test_corpus_join_marks_ambiguous_matches_without_a_key() -> None:
    """Two factories for one type record candidates and stay silent on the key."""
    second = _CONFIG_FILE.replace("browseRestClient", "browseRestClientAlt")
    files = (
        ("BrowseClient.java", extract_java_boundary("BrowseClient.java", _CLIENT_FILE)),
        ("ShopConfig.java", extract_java_boundary("ShopConfig.java", _CONFIG_FILE)),
        ("ShopConfigAlt.java", extract_java_boundary("ShopConfigAlt.java", second)),
    )
    edges = connections_for_corpus(files, "shop/checkout")
    (client_edge,) = [edge for edge in edges if edge.via.startswith("rest-client:")]
    assert client_edge.evidence["candidate_beans"] == [
        "browseRestClient",
        "browseRestClientAlt",
    ]
    assert "endpoint_key" not in client_edge.evidence
    assert "matched_bean" not in client_edge.evidence


def test_corpus_join_leaves_unmatched_clients_alone() -> None:
    """No factory for the type means the per-file edge passes through untouched."""
    result = extract_java_boundary("BrowseClient.java", _CLIENT_FILE)
    files = (("BrowseClient.java", result),)
    assert connections_for_corpus(files, "shop/checkout") == connections_for_boundary(
        result, "shop/checkout"
    )


def _server(text: str, filename: str = "ShopController.java"):
    return (filename, extract_java_boundary(filename, text))


_CONTROLLER_FILE = """package com.example.shop;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.GetMapping;
@RestController
@RequestMapping("/shop")
public class ShopController {
  @GetMapping("/browse")
  public Object browse() {
    return null;
  }
}
"""


_PATH_CLIENT_FILE = """package com.example.shop;
import org.eclipse.microprofile.rest.client.inject.RegisterRestClient;
@RegisterRestClient(configKey="browse-endpoint")
public interface BrowseClient {
  @jakarta.ws.rs.GET
  @jakarta.ws.rs.Path("/shop/browse")
  Object presentOffers(String authorization);
}
"""


def test_path_join_matches_client_to_controller() -> None:
    """A declared client path meeting one controller enriches, never resolves."""
    client = extract_java_boundary("BrowseClient.java", _PATH_CLIENT_FILE)
    files = (
        ("BrowseClient.java", client),
        _server(_CONTROLLER_FILE),
    )
    edges = connections_for_corpus(files, "shop/checkout")
    servers = [server for _, result in files for server in result.servers]
    enriched = connections_via_paths(edges, tuple(servers))
    (client_edge,) = [edge for edge in enriched if edge.via.startswith("rest-client:")]
    assert client_edge.status == "UNRESOLVED"
    assert client_edge.reason == "logical-only"
    assert client_edge.evidence["matched_controller"] == "com.example.shop.ShopController"
    assert client_edge.evidence["matched_paths"] == ["/shop/browse"]


def test_path_join_marks_ambiguous_controllers() -> None:
    """Two controllers on one path record candidates and stay unresolved."""
    second = _CONTROLLER_FILE.replace("ShopController", "ShopControllerAlt")
    client = extract_java_boundary("BrowseClient.java", _PATH_CLIENT_FILE)
    files = (
        ("BrowseClient.java", client),
        _server(_CONTROLLER_FILE),
        _server(second, "ShopControllerAlt.java"),
    )
    edges = connections_for_corpus(files, "shop/checkout")
    servers = [server for _, result in files for server in result.servers]
    (client_edge,) = [
        edge
        for edge in connections_via_paths(edges, tuple(servers))
        if edge.via.startswith("rest-client:")
    ]
    assert client_edge.evidence["candidate_controllers"] == [
        "com.example.shop.ShopController",
        "com.example.shop.ShopControllerAlt",
    ]
    assert "matched_controller" not in client_edge.evidence


def test_path_join_leaves_unmatched_paths_alone() -> None:
    """No shared path means the corpus edges pass through untouched."""
    client = extract_java_boundary("BrowseClient.java", _CLIENT_FILE)
    files = (("BrowseClient.java", client),)
    edges = connections_for_corpus(files, "shop/checkout")
    assert connections_via_paths(edges, ()) == edges


def test_path_join_ignores_client_own_interface() -> None:
    """A client interface is not its own server, even sharing @Path shapes."""
    client = extract_java_boundary("BrowseClient.java", _PATH_CLIENT_FILE)
    files = (("BrowseClient.java", client),)
    edges = connections_for_corpus(files, "shop/checkout")
    own_server = ServerMapping(
        owner="com.example.shop.BrowseClient",
        paths=("/shop/browse",),
        line=1,
        path="BrowseClient.java",
    )
    assert connections_via_paths(edges, (own_server,)) == edges


def test_path_join_flags_nickname_and_hidden_evidence() -> None:
    """Nickname restatements and doc-hidden flags ride along as evidence."""
    client = extract_java_boundary("BrowseClient.java", _PATH_CLIENT_FILE)
    files = (("BrowseClient.java", client),)
    edges = connections_for_corpus(files, "shop/checkout")
    server = ServerMapping(
        owner="com.example.shop.ShopController",
        paths=("/shop/browse",),
        operation_nicknames=("/shop/browse",),
        hidden_paths=("/shop/browse",),
        operation_labels=("Shop Service",),
        line=1,
        path="ShopController.java",
    )
    (client_edge,) = [
        edge
        for edge in connections_via_paths(edges, (server,))
        if edge.via.startswith("rest-client:")
    ]
    assert client_edge.status == "UNRESOLVED"
    assert client_edge.reason == "logical-only"
    assert client_edge.evidence["matched_controller"] == "com.example.shop.ShopController"
    assert client_edge.evidence["nickname_match"] is True
    assert client_edge.evidence["server_hidden"] is True


_REST_TEMPLATE_FILE = """package com.example.shop;
import org.springframework.web.client.RestTemplate;
public class ShopService {
  private RestTemplate restTemplate;
  private String baseUrl;
  public Object run() {
    restTemplate.exchange("https://api.example.com/v1/orders", null);
    restTemplate.getForObject(baseUrl, Object.class);
    return null;
  }
}
"""

_SOAP_CLIENT_FILE = """package com.example.shop;
import org.springframework.ws.client.core.WebServiceTemplate;
public class OrderClient {
  private WebServiceTemplate webServiceTemplate;
  public Object run() {
    webServiceTemplate.marshalSendAndReceive("https://soap.example.com/Order", null);
    return null;
  }
}
"""


def test_callsite_builds_rest_template_edge() -> None:
    """Literal-URL calls on typed fields become programmatic client edges."""
    result = extract_java_boundary("ShopService.java", _REST_TEMPLATE_FILE)
    files = (("ShopService.java", result),)
    edges = connections_for_corpus(files, "shop/checkout")
    by_method = {edge.evidence.get("method"): edge for edge in edges}
    exchange = by_method["exchange"]
    assert exchange.evidence["kind"] == "rest-template"
    assert exchange.to_logical == "https://api.example.com/v1/orders"
    assert exchange.reason == "programmatic-url"
    assert exchange.paths == ("/v1/orders",)
    assert exchange.status == "UNRESOLVED"
    variable = by_method["getForObject"]
    assert variable.reason == "programmatic-variable"
    assert variable.paths == ()
    assert variable.to_logical == "RestTemplate#restTemplate"


def test_callsite_unknown_receiver_yields_no_edge() -> None:
    """Calls on untyped receivers stay with facts, never become edges."""
    result = extract_java_boundary(
        "Helper.java",
        """package com.example.shop;
public class Helper {
  public Object run(String helper) {
    return helper.length();
  }
}
""",
    )
    assert connections_for_corpus((("Helper.java", result),), "shop/checkout") == ()


def test_soap_callsite_builds_soap_edge() -> None:
    """WebServiceTemplate calls become soap-flavored client edges."""
    result = extract_java_boundary("OrderClient.java", _SOAP_CLIENT_FILE)
    files = (("OrderClient.java", result),)
    (edge,) = connections_for_corpus(files, "shop/checkout")
    assert edge.evidence["kind"] == "soap"
    assert edge.to_logical == "https://soap.example.com/Order"
    assert edge.reason == "programmatic-url"
    assert edge.paths == ("/Order",)


def test_path_join_matches_literal_url_client_to_controller() -> None:
    """A literal-URL template path meets the controller exposing it."""
    result = extract_java_boundary("ShopService.java", _REST_TEMPLATE_FILE)
    controller = extract_java_boundary(
        "OrdersController.java",
        """package com.example.shop;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.bind.annotation.GetMapping;
@RestController
public class OrdersController {
  @GetMapping("/v1/orders")
  public Object list() {
    return null;
  }
}
""",
    )
    files = (("ShopService.java", result), ("OrdersController.java", controller))
    edges = connections_for_corpus(files, "shop/checkout")
    servers = [server for _, item in files for server in item.servers]
    enriched = connections_via_paths(edges, tuple(servers))
    (edge,) = [item for item in enriched if item.evidence.get("method") == "exchange"]
    assert edge.evidence["matched_controller"] == "com.example.shop.OrdersController"
    assert edge.evidence["matched_paths"] == ["/v1/orders"]


def test_python_module_calls_become_programmatic_edges() -> None:
    """httpx/requests literal calls join the registry without field types."""
    result = extract_python_boundary(
        "shop/client.py",
        'import httpx\ndef sync():\n    httpx.post("https://api.example.com/submit", json={})\n',
    )
    (edge,) = connections_for_python_calls(result.calls, "shop/checkout")
    assert edge.to_logical == "https://api.example.com/submit"
    assert edge.reason == "programmatic-url"
    assert edge.paths == ("/submit",)
    assert edge.evidence["kind"] == "rest-template"
    assert edge.status == "UNRESOLVED"


def test_java_client_meets_python_server() -> None:
    """One map, two languages: a Java client path joins a FastAPI server."""
    client = extract_java_boundary("BrowseClient.java", _PATH_CLIENT_FILE)
    python = extract_python_boundary(
        "shop/api.py",
        "from fastapi import FastAPI\napp = FastAPI()\n"
        '@app.get("/shop/browse")\ndef browse():\n    return {}\n',
    )
    edges = connections_for_corpus((("BrowseClient.java", client),), "shop/java")
    servers = list(python.servers)
    (edge,) = [
        item
        for item in connections_via_paths(edges, tuple(servers))
        if item.via.startswith("rest-client:")
    ]
    assert edge.evidence["matched_controller"] == "shop.api"
    assert edge.evidence["matched_paths"] == ["/shop/browse"]
    assert edge.status == "UNRESOLVED"
