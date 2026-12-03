# quant-sandbox 沙箱镜像（供 DockerExecutor 使用）
#
# 最小 Python + numpy 镜像，用于在容器内执行白名单因子表达式求值。
# 不包含任何项目源码——沙箱脚本 sandbox_runner.py 由 DockerExecutor
# 在运行时以只读方式挂载进容器（见 core/executor/docker_executor.py）。
#
# 构建：
#   docker build -t quant-sandbox:latest -f Dockerfile .
#
# 运行（配合 gVisor runsc runtime，见 docker_executor._build_docker_command）：
#   docker run --rm --runtime=runsc --network=none \
#     --cap-drop=ALL --security-opt=no-new-privileges --read-only \
#     -v <workdir>:/sandbox:ro -w /sandbox \
#     quant-sandbox:latest python sandbox_runner.py
#
# 镜像内部不带 gVisor——runsc 是宿主机 runtime，由 docker 守护进程在
# 执行时选择（--runtime=runsc）。镜像只提供 Python + numpy 运行环境。

FROM python:3.11-slim

# 只装 numpy（白名单求值脚本的唯一运行时依赖）
# 用清华 PyPI 镜像加速（直连 pypi.org 在国内极慢）
RUN pip install --no-cache-dir -i https://pypi.tuna.tsinghua.edu.cn/simple numpy

# 非 root 用户（纵深防御：即使容器内逃逸，也非 root）
RUN useradd --create-home --uid 10001 sandbox
USER sandbox

# 默认工作目录（运行时会被 -w /sandbox 覆盖）
WORKDIR /sandbox

# 默认命令（运行时会被覆盖为 python sandbox_runner.py）
CMD ["python", "sandbox_runner.py"]
