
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


def test_hub_kind_ignores_tencent_params():
    from linekit.captcha import hub_kind
    from linekit.site import Site

    site = Site(id="t", name="t", base_url="https://x", api_base="https://x/v1", captcha_params={"ticket": "", "randstr": ""})
    assert hub_kind(site) == ("", "")
