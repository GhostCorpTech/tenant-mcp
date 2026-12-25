import tenant_mcp


def test_version_is_semver() -> None:
    assert len(tenant_mcp.__version__.split(".")) == 3
