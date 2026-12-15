# Sourced by the workflows. Defines r2_put for the kater-sh-releases bucket, whose custom domain is kater.sh.
# Needs CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN, an R2 token limited to that bucket. Cloudflare's own
# API (which wrangler uses) refuses such a token; R2's S3 API accepts it, with the token ID as the key ID
# and the token's SHA-256 as the secret.
AWS_ACCESS_KEY_ID=$(curl -fsS -H "Authorization: Bearer ${CLOUDFLARE_API_TOKEN}" \
  https://api.cloudflare.com/client/v4/user/tokens/verify |
  python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["id"])')
AWS_SECRET_ACCESS_KEY=$(printf '%s' "${CLOUDFLARE_API_TOKEN}" | sha256sum | cut -d' ' -f1)
echo "::add-mask::${AWS_SECRET_ACCESS_KEY}"
export AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_DEFAULT_REGION=auto
export AWS_REQUEST_CHECKSUM_CALCULATION=when_required AWS_RESPONSE_CHECKSUM_VALIDATION=when_required

r2_put() {  # r2_put FILE KEY [CONTENT-TYPE]
  aws s3api put-object --endpoint-url "https://${CLOUDFLARE_ACCOUNT_ID}.r2.cloudflarestorage.com" \
    --bucket kater-sh-releases --key "$2" --body "$1" ${3:+--content-type "$3"} > /dev/null
  echo "Uploaded $2"
}
