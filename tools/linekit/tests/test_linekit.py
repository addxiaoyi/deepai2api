
# ------------------------------------------------------ captchahub 桥（映射）


def test_hub_kind_maps_known_fields():
    from linekit.captcha import hub_kind
    from linekit.site import Site

    cases = {
        "cf-turnstile-response": "turnstile",
        "h-captcha-response": "hcaptcha",
        "g-recaptcha-response": "recaptcha_v2",
        "fc-token": "funcaptcha",
    }
    for field_name, expected in cases.items():
        site = Site(id="t", name="t", base_url="https://x", api_base="https://x/v1", captcha_params={field_name: ""})
        kind, mapped = hub_kind(site)
        assert kind == expected, field_name
        assert mapped == field_name


def test_hub_kind_maps_tencent_to_hub():
    """腾讯防水墙现在归 hub 管（走打码平台），不再是「忽略」。

    行为在接打码平台时改过：以前 ticket/randstr 交给 from_browser，
    现在 captchahub 有了 tencent 种类（TencentTaskProxyless），
    统一走外部服务更稳。
    """
    from linekit.captcha import hub_kind
    from linekit.site import Site

    site = Site(id="t", name="t", base_url="https://x", api_base="https://x/v1", captcha_params=("ticket", "randstr"))
    assert hub_kind(site) == ("tencent", "ticket")


def test_hub_kind_still_empty_without_captcha():
    from linekit.captcha import hub_kind
    from linekit.site import Site

    site = Site(id="t", name="t", base_url="https://x", api_base="https://x/v1", captcha_params=())
    assert hub_kind(site) == ("", "")
