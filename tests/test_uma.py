from backend.collectors.uma import parse_cmdline_uma_params


def test_parse_cmdline_all_params_present():
    cmdline = "root=UUID=abc quiet amdgpu.gttsize=124928 ttm.pages_limit=31981568 amdgpu.vramlimit=512"
    out = parse_cmdline_uma_params(cmdline)
    assert out["gttsize_mib"] == 124928
    assert out["ttm_pages_limit"] == 31981568
    assert out["vramlimit_mib"] == 512


def test_parse_cmdline_no_uma_params():
    cmdline = "root=UUID=abc splash quiet loglevel=3"
    out = parse_cmdline_uma_params(cmdline)
    assert out == {"gttsize_mib": None, "ttm_pages_limit": None, "vramlimit_mib": None}


def test_parse_cmdline_empty_string():
    out = parse_cmdline_uma_params("")
    assert all(v is None for v in out.values())
