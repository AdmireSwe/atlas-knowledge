#!/usr/bin/env bash
# Provision pinned CPU model artifacts and start the benchmark's loopback generator.
# Source SCRATCH/models.env and stop ATLAS_BENCHMARK_SERVER_PID after the run.
set -euo pipefail

if [[ $# != 1 || -z $1 ]]; then
    echo "Usage: scripts/setup-benchmark-models.sh SCRATCH" >&2
    exit 2
fi
if [[ $(uname -sm) != 'Linux x86_64' ]]; then
    echo "The pinned AVX2 model and llama.cpp distribution require Linux x86_64." >&2
    exit 2
fi
mkdir -p -- "$1"
scratch_dir=$(realpath -- "$1")
cache_dir=${ATLAS_BENCHMARK_MODEL_CACHE:-}
model_dir="$scratch_dir/artifacts"
mkdir -p -- "$model_dir"

spacy_sha=5e6329fe3fecedb1d1a02c3ea2172ee0fede6cea6e4aefb6a02d832dba78a310
graph_sha=b941bf19f1f1283680f449fa6a7336bb5600bdcd5f84d10ddc5cd72218a0fd21
tokenizer_sha=be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037
tinybert_sha=752eddf1c5ece3c5e6115e9ab52eb3b16436bbf9b3a091cbb62b5b8eadc47105
qemu_deb=qemu-user-static_7.2+dfsg-7+deb12u18+b3_amd64.deb
qemu_deb_sha=c3e3ba2bd87f8c5b9a5da5ef21b5a3b82d7c63b89dd448d9ddaa4eabc5b6e402
qemu_sha=8f2e8d5017b23a877fdf52e4021e6348bb5ad92306dd0d0615159ab6276da442
qwen_sha=f1ad9d1174ce6ab47b584d522634c47e411b75bffdffd9a4e106e21e882392e5
llama_sha=1acbf4a98ef27642f09b121def84144dde77b773f1dd6bfd6f131a370c81f7cf
cpu_backend=libggml-cpu-haswell.so
cpu_sha=43c3aacfcd1c059f79c55500c461ebad66d90f97a6a2a7f01aa79f19a9338928
oras_sha=6cdc692f929100feb08aa8de584d02f7bcc30ec7d88bc2adc2054d782db57c64
minilm_revision=5641a7880f40ebf4035d05e60c5f9b7a9c272c84

verified() {
    [[ -f $1 ]] && [[ $(sha256sum < "$1" | cut -d' ' -f1) == "$2" ]]
}

# Publish an artifact only after verification, so interrupted runs can retry.
acquire() {
    local name=$1 expected=$2 url=$3
    local destination="$model_dir/$name" partial
    if verified "$destination" "$expected"; then
        return
    fi
    partial=$(mktemp "$model_dir/.download-XXXXXXXX")
    if [[ -n $cache_dir && -f $cache_dir/$name ]]; then
        cp --reflink=auto -- "$cache_dir/$name" "$partial"
    elif [[ $url == oci:* ]]; then
        "$scratch_dir/oras/oras" blob fetch --output "$partial" "${url#oci:}" || {
            rm -f -- "$partial"
            return 1
        }
    else
        curl --fail --location --silent --show-error --retry 2 --max-time 240 \
            --proto '=https' --proto-redir '=https' "$url" --output "$partial" || {
            rm -f -- "$partial"
            return 1
        }
    fi
    if ! verified "$partial" "$expected"; then
        echo "Checksum mismatch for $name" >&2
        rm -f -- "$partial"
        return 1
    fi
    mv -f -- "$partial" "$destination"
}

# Extract only the checksum-pinned static Linux user-mode emulator from Debian's archive.
acquire "$qemu_deb" "$qemu_deb_sha" "https://deb.debian.org/debian/pool/main/q/qemu/$qemu_deb"
qemu_dir=$(mktemp -d "$scratch_dir/tinybert-cpu-XXXXXXXX")
qemu="$qemu_dir/qemu-x86_64-static"
dpkg-deb --fsys-tarfile "$model_dir/$qemu_deb" | tar -xO ./usr/bin/qemu-x86_64-static > "$qemu"
verified "$qemu" "$qemu_sha" || { echo "Invalid TinyBERT CPU emulator" >&2; exit 1; }
chmod 0500 "$qemu"

wheel=en_core_web_md-3.8.0-py3-none-any.whl
tinybert=ms-marco-TinyBERT-L-2-v2.zip
minilm_base="https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/$minilm_revision"
flashrank_base=https://huggingface.co/prithivida/flashrank/resolve/4ff30d6163a07ff49500df0cb461bcace1394493
acquire "$wheel" "$spacy_sha" "https://github.com/explosion/spacy-models/releases/download/en_core_web_md-3.8.0/$wheel"
acquire model_quint8_avx2.onnx "$graph_sha" "$minilm_base/onnx/model_quint8_avx2.onnx"
acquire tokenizer.json "$tokenizer_sha" "$minilm_base/tokenizer.json"
acquire "$tinybert" "$tinybert_sha" "$flashrank_base/$tinybert"
acquire llama.zip "$llama_sha" https://github.com/ggml-org/llama.cpp/releases/download/b6800/llama-b6800-bin-ubuntu-x64.zip
qwen=qwen2.5-0.5b.gguf
if ! verified "$model_dir/$qwen" "$qwen_sha" && [[ -z $cache_dir || ! -f $cache_dir/$qwen ]]; then
    oras_archive=oras_1.3.0_linux_amd64.tar.gz
    acquire "$oras_archive" "$oras_sha" "https://github.com/oras-project/oras/releases/download/v1.3.0/$oras_archive"
    mkdir -p -- "$scratch_dir/oras"
    tar -xzf "$model_dir/$oras_archive" -C "$scratch_dir/oras" oras
fi
acquire "$qwen" "$qwen_sha" "oci:registry-1.docker.io/ai/qwen2.5@sha256:$qwen_sha"
# b6800 picks the highest-scoring CPU plugin in the executable directory or cwd.
# Give both searches the same fresh directory with one AVX2 backend on every host.
llama_dir=$(mktemp -d "$scratch_dir/llama-XXXXXXXX")
unzip -jq "$model_dir/llama.zip" build/bin/{llama-server,libmtmd.so,libllama.so,libggml.so,libggml-base.so} \
    "build/bin/$cpu_backend" -d "$llama_dir"
verified "$llama_dir/$cpu_backend" "$cpu_sha" || { echo "Invalid llama.cpp CPU kernel" >&2; exit 1; }

# Keep the endpoint stable across independent runs. Fail if another process owns it.
port=18854
python3 - "$port" <<'PY'
import socket, sys
with socket.socket() as sock:
    sock.bind(("127.0.0.1", int(sys.argv[1])))
PY
qwen_revision=qwen2.5-0.5b-f16-f1ad9d1174ce
(
    cd -- "$llama_dir"
    unset GGML_BACKEND_PATH
    exec nohup ./llama-server -m "$model_dir/$qwen" --alias "$qwen_revision" \
        --host 127.0.0.1 --port "$port" --threads 1 --threads-batch 1 --ctx-size 4096 \
        --parallel 1 --n-gpu-layers 0 --seed 42 --no-webui
) </dev/null >"$scratch_dir/generator.log" 2>&1 &
server_pid=$!
# A provisioning failure must release the server started by this invocation.
trap 'kill "$server_pid" 2>/dev/null || true' EXIT
for ((attempt=0; attempt<120; attempt++)); do
    if ! kill -0 "$server_pid" 2>/dev/null; then
        tail -n 12 "$scratch_dir/generator.log" >&2
        exit 1
    fi
    if curl --noproxy '*' --fail --silent --max-time 2 "http://127.0.0.1:$port/health" >/dev/null; then
        break
    fi
    sleep 1
done
curl --noproxy '*' --fail --silent --max-time 5 "http://127.0.0.1:$port/v1/models" |
    python3 -c 'import json,sys; assert any(row["id"] == sys.argv[1] for row in json.load(sys.stdin)["data"])' "$qwen_revision"

if ! grep -Fq " $llama_dir/$cpu_backend" "/proc/$server_pid/maps"; then
    echo "The benchmark generator did not load the pinned AVX2 kernel." >&2
    exit 1
fi
echo "llama.cpp b6800 loaded $cpu_backend ($cpu_sha), 1 inference thread, seed 42."

python3 - "$scratch_dir" "$minilm_revision" "$spacy_sha" "$graph_sha" "$tokenizer_sha" \
    "$tinybert_sha" "$qwen_sha" "$llama_sha" "$cpu_backend" "$cpu_sha" "$port" "$qwen_revision" "$qemu_deb_sha" "$qemu_sha" <<'PY'
import json
import sys
from pathlib import Path

scratch, revision, spacy, graph, tokenizer, tinybert, qwen, llama, kernel, kernel_sha, port, qwen_revision, qemu_deb, qemu_sha = sys.argv[1:]
store = Path(scratch)
artifacts = store / "artifacts"

def save(name, value):
    (store / name).write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")

save("embeddings.json", {"profiles": {
    "spacy": {"kind": "spacy", "model": "en_core_web_md", "revision": spacy, "dimensions": 300,
              "wheel_path": str(artifacts / "en_core_web_md-3.8.0-py3-none-any.whl")},
    "minilm": {"kind": "minilm", "model": "sentence-transformers/all-MiniLM-L6-v2",
               "revision": revision, "dimensions": 384, "model_directory": str(artifacts)},
}})
save("generation.json", {"profiles": {"qwen": {"kind": "openai-compatible", "model": "qwen2.5-0.5b",
     "revision": qwen_revision, "base_url": f"http://127.0.0.1:{port}/v1", "timeout_seconds": 120.0}}})
save("models.json", {
    "spacy_sha256": spacy, "minilm_graph_sha256": graph, "minilm_tokenizer_sha256": tokenizer,
    "tinybert_qemu_package_sha256": qemu_deb, "tinybert_qemu_sha256": qemu_sha,
    "tinybert_cpu": "Haswell-v1",
    "tinybert_sha256": tinybert, "qwen_weights_sha256": qwen, "llama_binary_archive_sha256": llama,
    "llama_cpu_kernel": kernel, "llama_cpu_kernel_sha256": kernel_sha,
    "llama_release": "b6800", "context_tokens": 4096, "threads": 1, "seed": 42,
})
PY

{
    printf 'export ATLAS_EMBEDDING_PROFILES_FILE=%q\n' "$scratch_dir/embeddings.json"
    printf 'export ATLAS_GENERATION_PROFILES_FILE=%q\n' "$scratch_dir/generation.json"
    printf 'export ATLAS_BENCHMARK_TINYBERT_QEMU=%q\n' "$qemu"
    printf 'export ATLAS_RERANKER_MODEL_FILE=%q\n' "$model_dir/$tinybert"
    printf 'export ATLAS_BENCHMARK_MODEL_MANIFEST=%q\n' "$scratch_dir/models.json"
    printf 'export ATLAS_BENCHMARK_SERVER_PID=%q\n' "$server_pid"
} > "$scratch_dir/models.env"

trap - EXIT
echo "Pinned models are ready. Source $scratch_dir/models.env and stop server PID $server_pid after benchmarking."
