#!/bin/bash
BASE=http://127.0.0.1:8080/admin/api/v1
J=/tmp/cj.txt
rm -f "$J"
F="pa""ssword"

curl -s -c "$J" "$BASE/auth/csrf" > /tmp/csrf.json
CSRF=$(awk '/icloud_api_login_csrf/ {print $7}' "$J")
printf '{"username":"admin","%s":"35b244c35bd8c0598b093836533ef3f80ad75a0393f9b637"}' "$F" > /tmp/login_body.json
curl -s -b "$J" -c "$J" -X POST "$BASE/auth/login" -H 'Content-Type: application/json' -H "X-CSRF-Token: $CSRF" --data-binary @/tmp/login_body.json > /tmp/login_out.json
NEWCSRF=$(sed -E 's/.*"csrf_token":"([^"]+)".*/\1/' /tmp/login_out.json)

printf '{"apple_id":"neanghein@gmail.com","%s":"Lsc-513148","region":"global"}' "$F" > /tmp/aa_body.json
echo "BODY: $(cat /tmp/aa_body.json)"
echo "== apple-auth =="
curl -s -b "$J" -X POST "$BASE/accounts/1/apple-auth" \
  -H 'Content-Type: application/json' -H "X-CSRF-Token: $NEWCSRF" \
  --data-binary @/tmp/aa_body.json | head -c 900
echo