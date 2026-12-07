# Sourced by the landing steps of merge.yml and assess-merge.yml, which hold a landing while the
# merge queue on `main` is busy. Reads REPO, QUEUE_TOKEN and QUEUE_STALE_SECONDS.

# The merge queue on `main`, as `idle` or a sentence saying what it holds. A repository without a
# merge queue is idle, and so is one whose oldest entry was enqueued at least QUEUE_STALE_SECONDS
# ago. Any failure to read it fails, rather than reading as idle.
queue_state() {
  local q total oldest since
  q="$(GH_TOKEN="$QUEUE_TOKEN" gh api graphql \
         -f query='query($o:String!,$n:String!){ repository(owner:$o,name:$n){ mergeQueue(branch:"main"){ entries(first:1){ totalCount nodes{ enqueuedAt } } } } }' \
         -f o="${REPO%/*}" -f n="${REPO#*/}" \
         --jq '.data.repository | if .mergeQueue == null then "0 " else (.mergeQueue.entries | "\(.totalCount) \(.nodes[0].enqueuedAt // "")") end')" || return 1
  total="${q%% *}"; oldest="${q#* }"
  [[ "$total" =~ ^[0-9]+$ ]] && [[ "$QUEUE_STALE_SECONDS" =~ ^[0-9]+$ ]] || return 1
  if [ "$total" = 0 ] || [ -z "$oldest" ]; then
    echo idle; return 0
  fi
  since="$(date -u -d "$oldest" +%s)" || return 1
  if [ $(( $(date -u +%s) - since )) -ge "$QUEUE_STALE_SECONDS" ]; then
    echo idle; return 0
  fi
  echo "the merge queue holds $total pull request(s), the oldest enqueued $oldest"
}
