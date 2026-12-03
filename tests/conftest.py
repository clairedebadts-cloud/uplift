def pytest_configure(config):
    config.addinivalue_line("markers", "live: needs the staging Supabase project (SUPABASE_TEST_*); skipped otherwise")
