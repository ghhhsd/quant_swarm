#!/usr/bin/env bash
# gVisor 真机验证：在 WSL2 Ubuntu 内安装独立 Docker Engine + runsc
# 用法：sudo bash /mnt/d/softwares/IDE/workSpace/quant_swarm2/scripts/setup_gvisor_wsl.sh
set -euo pipefail

echo "=== [0/6] 强制 apt 走 IPv4（WSL2 IPv6 握手失败） ==="
echo 'Acquire::ForceIPv4 "true";' > /etc/apt/apt.conf.d/99force-ipv4

echo "=== [1/6] 添加阿里云 Docker 镜像 GPG key 与 apt 源 ==="
install -m 0755 -d /etc/apt/keyrings
rm -f /etc/apt/keyrings/docker.gpg
curl -4 -fsSL https://mirrors.aliyun.com/docker-ce/linux/ubuntu/gpg | gpg --dearmor -o /etc/apt/keyrings/docker.gpg
chmod a+r /etc/apt/keyrings/docker.gpg
ARCH=$(dpkg --print-architecture)
CODENAME=$(. /etc/os-release && echo "$VERSION_CODENAME")
echo "deb [arch=${ARCH} signed-by=/etc/apt/keyrings/docker.gpg] https://mirrors.aliyun.com/docker-ce/linux/ubuntu ${CODENAME} stable" > /etc/apt/sources.list.d/docker.list

echo "=== [2/6] 安装 Docker Engine ==="
apt-get update -y
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

echo "=== [3/6] 安装 gVisor runsc（手动下载 tarball，正确 arch=x86_64） ==="
# WSL2 DNS 只返回 IPv6，用 --resolve 强制指定 storage.googleapis.com 的 IPv4
GCS_IP="34.153.2.27"
RESOLVE_OPT="--resolve storage.googleapis.com:443:${GCS_IP}"
cd /tmp
curl -4 -fSL ${RESOLVE_OPT} -o gvisor.tar.zstd "https://storage.googleapis.com/gvisor/releases/release/latest/x86_64/gvisor.tar.zstd"
curl -4 -fSL ${RESOLVE_OPT} -o gvisor.tar.zstd.sha512 "https://storage.googleapis.com/gvisor/releases/release/latest/x86_64/gvisor.tar.zstd.sha512"
sha512sum -c gvisor.tar.zstd.sha512
tar --zstd -xf gvisor.tar.zstd -C /usr/local/bin
rm -f gvisor.tar.zstd gvisor.tar.zstd.sha512
/usr/local/bin/runsc --version

echo "=== [4/6] runsc install 注册 Docker runtime ==="
runsc install 2>&1 || /usr/local/bin/runsc install 2>&1 || true

echo "=== [5/6] 启动 dockerd ==="
systemctl enable docker
systemctl restart docker
sleep 3

echo "=== [6/6] 验证 ==="
docker version --format 'Docker Server: {{.Server.Version}}'
docker info --format 'Runtimes: {{.Runtimes}}' 2>/dev/null | tr ',' '\n' | grep -i runsc && echo "runsc runtime 已注册" || echo "WARN: runsc 未在 info 中列出"
echo "=== DONE ==="
