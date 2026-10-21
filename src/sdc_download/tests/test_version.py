def test_version():
    from sdc_download import __version__

    assert __version__ != "0.0.0"
