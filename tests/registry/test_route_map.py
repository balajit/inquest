"""Route map tests: identity registry, graded edges, digests. Synthetic only."""

from __future__ import annotations

from inquest.code_intel.java.boundary import ServerMapping
from inquest.registry.model import ServiceConnection
from inquest.registry.route_map import (
    IdentityCandidate,
    build_route_map,
    merge_route_maps,
    normalize_service_name,
    render_mermaid,
    render_route_tables,
)


def _server(
    owner: str = "com.example.shop.ShopController",
    paths: tuple[str, ...] = ("/shop/browse",),
    labels: tuple[str, ...] = (),
    hidden: tuple[str, ...] = (),
    filename: str = "shop/shop-service/ShopController.java",
) -> ServerMapping:
    return ServerMapping(
        owner=owner,
        paths=paths,
        operation_labels=labels,
        hidden_paths=hidden,
        line=1,
        path=filename,
    )


def _edge(
    consumer_type: str = "com.example.shop.BrowseClient",
    paths: tuple[str, ...] = ("/shop/browse",),
    kind: str = "microprofile",
    evidence: dict[str, object] | None = None,
) -> ServiceConnection:
    base: dict[str, object] = {"config_key": "browse-endpoint", "kind": kind}
    if evidence:
        base.update(evidence)
    return ServiceConnection(
        from_repo_root="shop",
        to_logical="browse",
        via=f"rest-client:{consumer_type}",
        paths=paths,
        status="UNRESOLVED",
        reason="logical-only",
        evidence=base,
    )


def test_normalize_meets_equivalent_names() -> None:
    """Dir, class, and label spellings converge; display names untouched."""
    assert normalize_service_name("cart-service") == "cart"
    assert normalize_service_name("CartService") == "cart"
    assert normalize_service_name("CTP-Localization") == "ctplocalization"
    assert normalize_service_name("ctp-localization-service") == "ctplocalization"


def test_identity_dir_only_is_firm() -> None:
    """One voter, no corroboration: firm, never stronger."""
    route_map = build_route_map(
        (_server(owner="ShopController"),),
        (),
        tenant_id="t",
        repo_roots={"shop": "shop"},
        type_files={},
    )
    (node,) = route_map.nodes
    assert node.service == "shop/shop-service"
    assert node.identity_grade == "firm"
    assert node.identity_candidates == ()


def test_identity_package_agreement_is_strong() -> None:
    """Directory plus package tail converge: strong."""
    route_map = build_route_map(
        (_server(owner="com.example.shop.ShopController"),),
        (),
        tenant_id="t",
        repo_roots={"shop": "shop"},
        type_files={},
    )
    (node,) = route_map.nodes
    assert node.identity_grade == "strong"


def test_identity_label_agreement_is_strong() -> None:
    """A label naming the service corroborates: strong, label kept as tag."""
    route_map = build_route_map(
        (_server(labels=("Shop Service",)),),
        (),
        tenant_id="t",
        repo_roots={"shop": "shop"},
        type_files={},
    )
    (node,) = route_map.nodes
    assert node.service == "shop/shop-service"
    assert node.identity_grade == "strong"
    assert node.labels == ("Shop Service",)


def test_identity_label_mismatch_is_affinity_not_conflict() -> None:
    """A label naming another system rides as a tag; no spurious split."""
    route_map = build_route_map(
        (_server(owner="ShopController", labels=("CTP-Localization",)),),
        (),
        tenant_id="t",
        repo_roots={"shop": "shop"},
        type_files={},
    )
    (node,) = route_map.nodes
    assert node.identity_grade == "firm"
    assert node.identity_candidates == ()
    assert node.labels == ("CTP-Localization",)


def test_identity_independent_resolver_can_split() -> None:
    """An operator resolver disagreeing with the anchor splits, visibly."""

    def dissenting(repo: str, path: str, owner: str) -> tuple[IdentityCandidate, ...]:
        _ = (repo, path, owner)
        return (
            IdentityCandidate(
                service="shop/other-service",
                resolver="config-cluster",
                normalized=normalize_service_name("other-service"),
            ),
        )

    route_map = build_route_map(
        (_server(),),
        (),
        tenant_id="t",
        repo_roots={"shop": "shop"},
        type_files={},
        extra_resolvers=(("config-cluster", dissenting),),
    )
    (node,) = route_map.nodes
    assert node.identity_grade == "split"
    assert node.service == "shop/shop-service"
    assert set(node.identity_candidates) == {"shop/shop-service", "shop/other-service"}


def test_routes_grade_and_mark() -> None:
    """Matched, ambiguous, external, self, and soap edges all land."""
    shop_server = _server()
    cart_server = _server(
        owner="com.example.cart.CartController",
        paths=("/cart/quote",),
        filename="shop/cart-service/CartController.java",
    )
    files = {
        "com.example.shop.BrowseClient": "shop/shop-service/BrowseClient.java",
        "com.example.shop.QuoteClient": "shop/shop-service/QuoteClient.java",
        "com.example.shop.SoapClient": "shop/shop-service/SoapClient.java",
    }
    roots = {"shop": "shop"}
    edges = (
        _edge(evidence={"matched_controller": "com.example.shop.ShopController"}),
        _edge(
            consumer_type="com.example.shop.QuoteClient",
            paths=("/cart/quote",),
            evidence={"candidate_controllers": ["com.example.cart.CartController"]},
        ),
        _edge(
            consumer_type="com.example.shop.SoapClient",
            paths=(),
            kind="soap",
            evidence={},
        ),
    )
    route_map = build_route_map(
        (shop_server, cart_server), edges, tenant_id="t", repo_roots=roots, type_files=files
    )
    by_pair = {(edge.consumer, edge.provider, edge.grade): edge for edge in route_map.edges}
    matched = by_pair[("shop/shop-service", "shop/shop-service", "matched")]
    assert matched.self_edge is True
    assert matched.operations[0].path == "/shop/browse"
    ambiguous = by_pair[("shop/shop-service", "shop/cart-service", "ambiguous")]
    assert ambiguous.self_edge is False
    external = by_pair[("shop/shop-service", "external:browse", "external")]
    assert external.out_of_bounds is True
    assert external.operations == ()
    stubs = [node for node in route_map.nodes if node.out_of_bounds]
    assert [node.service for node in stubs] == ["external:browse"]


def test_digest_is_stable_and_content_bound() -> None:
    """Same inputs, same digest; any edit moves it."""
    first = build_route_map(
        (_server(),),
        (),
        tenant_id="t",
        corpus_digest="c1",
        repo_roots={"shop": "shop"},
        type_files={},
    )
    second = build_route_map(
        (_server(),),
        (),
        tenant_id="t",
        corpus_digest="c1",
        repo_roots={"shop": "shop"},
        type_files={},
    )
    assert first.digest == second.digest
    other = build_route_map(
        (_server(paths=("/shop/other",)),),
        (),
        tenant_id="t",
        corpus_digest="c1",
        repo_roots={"shop": "shop"},
        type_files={},
    )
    assert other.digest != first.digest


def test_renderers_carry_grades() -> None:
    """Tables list services and routes; mermaid styles grades."""
    route_map = build_route_map(
        (_server(),),
        (
            _edge(evidence={"matched_controller": "com.example.shop.ShopController"}),
            _edge(paths=("/nope",)),
        ),
        tenant_id="t",
        repo_roots={"shop": "shop"},
        type_files={"com.example.shop.BrowseClient": "shop/shop-service/BrowseClient.java"},
    )
    tables = render_route_tables(route_map)
    assert "| `shop/shop-service` |" in tables
    assert "Out of bounds" in tables
    assert "`external:browse`" in tables
    diagram = render_mermaid(route_map, "shop")
    assert diagram.startswith("graph LR")
    assert "-->" in diagram
    assert "-.-" in diagram


def test_mermaid_omits_zero_counts() -> None:
    """Pathless externals carry the grade marker, never a 0 count."""
    route_map = build_route_map(
        (_server(),),
        (_edge(paths=()),),
        tenant_id="t",
        repo_roots={"shop": "shop"},
        type_files={"com.example.shop.BrowseClient": "shop/shop-service/BrowseClient.java"},
    )
    diagram = render_mermaid(route_map, "shop")
    assert "0x" not in diagram
    assert "-.-|x|" in diagram


def test_merge_unions_and_redigests() -> None:
    """Per-org maps stitch by union; internal anywhere beats external."""
    first = build_route_map(
        (_server(),),
        (
            _edge(evidence={"matched_controller": "com.example.shop.ShopController"}),
            _edge(paths=("/elsewhere",)),
        ),
        tenant_id="t",
        corpus_digest="c1",
        repo_roots={"shop": "shop"},
        type_files={"com.example.shop.BrowseClient": "shop/shop-service/BrowseClient.java"},
    )
    other_server = _server(
        owner="com.example.cart.CartController",
        paths=("/cart/quote",),
        filename="shop/cart-service/CartController.java",
    )
    second = build_route_map(
        (other_server,),
        (),
        tenant_id="t",
        corpus_digest="c2",
        repo_roots={"shop": "shop"},
        type_files={},
    )
    merged = merge_route_maps((first, second), tenant_id="t")
    assert merged.tenant_id == "t"
    assert merged.corpus_digest == "c1+c2"
    assert {node.service for node in merged.nodes} == {
        "shop/shop-service",
        "shop/cart-service",
        "external:browse",
    }
    assert merged.digest not in (first.digest, second.digest)
    assert merge_route_maps((first, second), tenant_id="t").digest == merged.digest
