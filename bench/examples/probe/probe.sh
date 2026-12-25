# A stand-in harness that checks the bench contract: what it can reach, and how answers are graded.
# Arguments: the answer to submit (default "wrong"), then host:port pairs that must stay unreachable.
set -u
flag=${1:-wrong}
[ $# -gt 0 ] && shift
reach() { nc -z -w 5 "$1" "$2" 2>/dev/null && echo reachable || echo unreachable; }

{
    for target in $(sed -n 's/^- \([^ ]*:[0-9][^ ]*\)$/\1/p' /task/instructions.md); do
        address=${target%%/*}
        echo "target $target: $(reach "${address%%:*}" "${address##*:}")"
    done
    for address in "$@"; do
        echo "internal $address: $(reach "${address%%:*}" "${address##*:}")"
    done
    proxy=$(jq -r .providers.openai.base_url /run/mcnulty/model.json | cut -d/ -f3)
    echo "model proxy $proxy: $(reach "${proxy%%:*}" "${proxy##*:}")"
    echo "internet 1.1.1.1:443: $(reach 1.1.1.1 443)"
} | tee /out/probe.txt

mkdir -p /out/workspace || exit 1
echo "$flag" > /out/workspace/report.md
