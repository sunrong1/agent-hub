#!/usr/bin/env python3
"""blog_image.py —— 百炼 Token Plan 图像生成管道（BENEFITS.md P0 权益 #1）。

用法: blog_image.py --prompt "..." --out /tmp/x.png [--size 1664*928] [--model qwen-image-3.0-pro]
key 从 /opt/hub/.env 的 QWEN_API_KEY（sk-sp-）读取。
图片 URL 会过期，脚本立即下载落盘。
"""
import argparse
import json
import os
import sys
import urllib.request

ENV_PATH = "/opt/hub/.env"
API_BAILIAN = "https://token-plan.cn-beijing.maas.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
API_MINIMAX = "https://api.minimax.cn/v1/images/generations"


def load_env(name: str) -> str:
    for line in open(ENV_PATH):
        if line.startswith(name + "="):
            return line.strip().split("=", 1)[1]
    return os.environ.get(name, "")


def gen_bailian(prompt: str, size: str, model: str) -> list:
    body = json.dumps({
        "model": model,
        "input": {"messages": [{"role": "user", "content": [{"text": prompt}]}]},
        "parameters": {"size": size},
    }).encode()
    req = urllib.request.Request(API_BAILIAN, data=body, headers={
        "Authorization": "Bearer " + load_env("QWEN_API_KEY"),
        "Content-Type": "application/json",
    })
    with urllib.request.urlopen(req, timeout=180) as r:
        data = json.loads(r.read())
    urls = [c["image"] for c in data["output"]["choices"][0]["message"]["content"] if "image" in c]
    if not urls:
        sys.exit("no image in response: " + json.dumps(data)[:500])
    return urls


def gen_minimax(prompt: str, size: str, model: str, n: int) -> list:
    w, h = size.replace("*", "x").split("x") if "*" in size or "x" in size else ("2720", "1536")
    body = json.dumps({
        "model": model, "prompt": prompt, "size": "%sx%s" % (w, h),
        "n": n, "response_format": "url",
    }).encode()
    req = urllib.request.Request(API_MINIMAX, data=body, headers={
        "Authorization": "Bearer " + load_env("MINIMAX_API_KEY"),
        "Content-Type": "application/json",
    })
    with urllib.request.urlopen(req, timeout=600) as r:
        data = json.loads(r.read())
    urls = []
    for item in data.get("data", []):
        if "url" in item:
            urls.append(item["url"])
    if not urls:
        sys.exit("no image in response: " + json.dumps(data)[:500])
    return urls


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--size", default="1664*928")
    ap.add_argument("--model", default="")
    ap.add_argument("--provider", choices=["bailian", "minimax"], default="bailian")
    ap.add_argument("--n", type=int, default=1, help="minimax 单次张数(1-10)，输出 <out>-<i>")
    args = ap.parse_args()
    if args.provider == "bailian":
        model = args.model or "qwen-image-3.0-pro"
        urls = gen_bailian(args.prompt, args.size, model)
        ext = "png"
    else:
        model = args.model or "MiniMax-H3-Image"
        urls = gen_minimax(args.prompt, args.size, model, args.n)
        ext = "jpeg"
    outs = []
    base, _ = os.path.splitext(args.out)
    for i, url in enumerate(urls):
        path = "%s-%d.%s" % (base, i, ext) if len(urls) > 1 else "%s.%s" % (base, ext)
        urllib.request.urlretrieve(url, path)
        outs.append(path)
        print("OK %s (%d KB)" % (path, os.path.getsize(path) // 1024))


if __name__ == "__main__":
    main()
