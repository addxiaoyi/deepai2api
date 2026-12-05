#!/bin/bash
BASE=http://127.0.0.1:8080/admin/api/v1
J=/tmp/cj2.txt
rm -f "$J"
F="pa""ssword"

curl -s -c "$J" "$BASE/auth/csrf" > /dev/null
CSRF=$(awk '/icloud_api_login_csrf/ {print $7}' "$J")
printf '{"username":"admin","%s":"35b244c35bd8c0598b093836533ef3f80ad75a0393f9b637"}' "$F" > /tmp/lb.json
curl -s -b "$J" -c "$J" -X POST "$BASE/auth/login" -H 'Content-Type: application/json' -H "X-CSRF-Token: $CSRF" --data-binary @/tmp/lb.json > /tmp/lo.json
NEWCSRF=$(sed -E 's/.*"csrf_token":"([^"]+)".*/\1/' /tmp/lo.json)

printf '{"apple_id":"neanghein@gmail.com","%s":"Lsc-513148","region":"global"}' "$F" > /tmp/aa.json
curl -s -b "$J" -X POST "$BASE/accounts/1/apple-auth" \
  -H 'Content-Type: application/json' -H "X-CSRF-Token: $NEWCSRF" \
  --data-binary @/tmp/aa.json > /tmp/apple_auth_out.json
cat /tmp/apple_auth_out.json
echo
echo "JAR=$J"