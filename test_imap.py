import imaplib

PW = "nmqc-aaia-dzbv-ezay"
for user in ("neanghein@gmail.com", "neanghein@icloud.com", "neanghein@me.com"):
    try:
        m = imaplib.IMAP4_SSL("imap.mail.me.com", 993)
        m.login(user, PW)
        print("OK", user)
        m.logout()
    except Exception as exc:
        print("FAIL", user, type(exc).__name__, str(exc)[:120])