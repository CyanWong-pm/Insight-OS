from insight_os.product.signup import classify_signup, detect_post_signup


def test_classify_email_password():
    inputs = [
        {"type": "text", "placeholder": "First name"},
        {"type": "email", "placeholder": "Email address"},
        {"type": "password", "placeholder": "Password"},
    ]
    assert classify_signup(inputs, ["Create Account"]) == "email_password"


def test_classify_magic_link():
    inputs = [{"type": "email", "placeholder": "Email"}]
    assert classify_signup(inputs, ["Email me a sign-up link"]) == "magic_link"


def test_classify_email_then_password():
    inputs = [{"type": "email", "placeholder": "Email address"}]
    assert classify_signup(inputs, ["Continue"]) == "email_then_password"


def test_classify_oauth():
    assert classify_signup([], ["Continue with Google"]) == "oauth"


def test_classify_unknown():
    assert classify_signup([], []) == "unknown"


def test_detect_check_email():
    assert detect_post_signup("Activate your account using the confirmation link", "https://x/signup") == "check_email"


def test_detect_login_page():
    assert detect_post_signup("Welcome back | Password | Continue", "https://x/login") == "login_page"


def test_detect_logged_in():
    assert detect_post_signup("Dashboard", "https://app.example.com/dashboard") == "logged_in"


def test_detect_already_exists():
    assert detect_post_signup("This email is already registered", "https://x/signup") == "already_exists"


def test_detect_still_signing_up():
    assert detect_post_signup("Email is required", "https://x/signup") == "still_signing_up"
