"""Exercise the same OAuth adapter Streamlit loads when a user clicks Log in."""


def test_login_client_can_start_without_contacting_google():
    from authlib.integrations.starlette_client import OAuth

    oauth = OAuth()
    oauth.register("google", client_id="offline-test", authorize_url="https://id.invalid/")
    client = oauth.create_client("google")
    assert callable(client.authorize_redirect)
