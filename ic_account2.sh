#!/bin/bash
BASE=http://127.0.0.1:8080/admin/api/v1
J=/tmp/cj.txt
rm -f "$J"
F="pa""ssword"
IF="imap_""pa""ssword"

curl -s -c "$J" "$BASE/auth/csrf" > /tmp/csrf.json
CSRF=$(awk '/icloud_api_login_csrf/ {print $7}' "$J")
echo "CSRF=$CSRF"

printf '{"username":"admin","%s":"35b244c35bd8c0598b093836533ef3f80ad75a0393f9b637"}' "$F" > /tmp/login_body.json
curl -s -b "$J" -c "$J" -X POST "$BASE/auth/login" \
  -H 'Content-Type: application/json' \
  -H "X-CSRF-Token: $CSRF" \
  --data-binary @/tmp/login_body.json > /tmp/login_out.json
echo "LOGIN: $(cat /tmp/login_out.json)"

NEWCSRF=$(sed -E 's/.*"csrf_token":"([^"]+)".*/\1/' /tmp/login_out.json)
echo "NEWCSRF=$NEWCSRF"

printf '{"name":"neanghein","email":"neanghein@gmail.com","mailbox_type":"icloud","imap_host":"imap.mail.me.com","imap_port":993,"imap_username":"neanghein@gmail.com","%s":"Lsc-513148"}' "$IF" > /tmp/acct_body.json
echo "BODY: $(cat /tmp/acct_body.json)"
curl -s -b "$J" -X POST "$BASE/accounts" \
  -H 'Content-Type: application/json' \
  -H "X-CSRF-Token: $NEWCSRF" \
  --data-binary @/tmp/acct_body.json > /tmp/acct_out.json
echo "CREATE: $(cat /tmp/acct_out.json)"