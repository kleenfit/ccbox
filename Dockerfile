# syntax=docker/dockerfile:1@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# ccbox 镜像：在容器里跑 Claude Code 和 Codex CLI，可选 Antigravity CLI、Cursor CLI（Mac，Apple 芯片）
# 构建命令为 ccbox build，构建上下文仅包含 .dockerignore 明确列出的镜像输入。
ARG NODE_IMAGE=node:24-trixie-slim@sha256:fc3d17e5f2086c620cceb5410af6a7b1e44e6e3079865fbd991101784c896fe6
FROM $NODE_IMAGE

ARG DEBIAN_FRONTEND=noninteractive
ENV LANG=C.UTF-8 \
    TZ=UTC

# 1) 系统软件
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      bash ca-certificates curl git jq ripgrep less file zip unzip xz-utils procps gawk \
      bsdextrautils bind9-dnsutils iproute2 make tzdata \
      iptables \
      python3 python3-pip python3-venv \
      poppler-utils qpdf ghostscript pngquant unpaper \
      tesseract-ocr tesseract-ocr-eng tesseract-ocr-chi-sim \
      imagemagick \
      fontconfig fonts-noto-cjk fonts-liberation2 fonts-crosextra-carlito fonts-crosextra-caladea \
      libreoffice-writer-nogui libreoffice-impress-nogui \
      pandoc \
 && rm -rf /var/lib/apt/lists/* \
 && command -v setpriv >/dev/null

# 2) Python 常用包，装进系统 Python 的 /usr/local（属于 root，容器里的 CC 改不了）。
#    去掉 EXTERNALLY-MANAGED 标记后，容器里执行 `pip install` 会自动装进 ~/.local，
#    容器一退出就清掉；项目长期要用的包放项目自己的虚拟环境。
RUN rm -f /usr/lib/python3*/EXTERNALLY-MANAGED \
 && pip3 install --no-cache-dir --root-user-action=ignore \
      pymupdf pypdf pdfplumber pikepdf python-docx python-pptx reportlab img2pdf pillow \
      matplotlib numpy pyyaml httpx pytest mcp ocrmypdf uv

# 2b) WebKit 运行库：给 Playwright 的无头 WebKit（和 Safari、WKWebView 同核）截图自检用。
#     只装系统库，浏览器本体不进镜像，由各项目下载到自己的目录里（见 /opt/ccbox/guide.md）。
#     清单照 Playwright 1.65.1 为 Debian 13 列的 WebKit 依赖（arm64 与 x64 相同，共 56 个包）。
#     放在 Claude Code 前面：ccbox build 每次都重装 Claude Code 及之后的层，
#     这一层只要基础镜像没更新就直接用缓存。
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      libsoup-3.0-0 gstreamer1.0-libav gstreamer1.0-plugins-bad gstreamer1.0-plugins-base gstreamer1.0-plugins-good \
      libatk-bridge2.0-0t64 libatk1.0-0t64 libcairo2 libdbus-1-3 libdrm2 libegl1 libenchant-2-2 libepoxy0 libevdev2 \
      libfontconfig1 libfreetype6 libgbm1 libgdk-pixbuf-2.0-0 libgles2 libglib2.0-0t64 libglx0 libgstreamer-gl1.0-0 \
      libgstreamer-plugins-base1.0-0 libgstreamer1.0-0 libgtk-4-1 libgudev-1.0-0 libharfbuzz-icu0 libharfbuzz0b \
      libhyphen0 libicu76 libjpeg62-turbo liblcms2-2 libmanette-0.2-0 libnotify4 libopengl0 libopenjp2-7 libopus0 \
      libpango-1.0-0 libpng16-16t64 libproxy1v5 libsecret-1-0 libwayland-client0 libwayland-egl1 libwayland-server0 \
      libwebp7 libwebpdemux2 libwoff1 libx11-6 libxcomposite1 libxdamage1 libxkbcommon0 libxml2 libxslt1.1 \
      libatomic1 libevent-2.1-7t64 libavif16 \
 && rm -rf /var/lib/apt/lists/*

# 3) Claude Code。npm 包里带的是原生程序；装在 /usr/local，属于 root，
#    容器里改不了，也不会自动更新。按需更新用 ccbox image build --only claude。
ARG CLAUDE_CODE_VERSION=2.1.346
ARG CC_CACHEBUST=0
RUN npm install -g --no-fund --no-audit "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
 && npm cache clean --force \
 && CLAUDE_CONFIG_DIR=/tmp/cc-check claude --version \
 && rm -rf /tmp/cc-check

# 3b) Codex CLI（ccbox --agent codex）。npm 包里带的同样是原生程序，同样装在 /usr/local、属于 root。
#     放在 CC_CACHEBUST 后面，只影响新镜像的完整构建。仅更新 Codex 用 ccbox image build --only codex。
#     ccbox.agents 标签写明镜像里装了哪些 agent；ccbox 靠它判断旧镜像要不要重建。
ARG CODEX_VERSION=0.177.4
RUN npm install -g --no-fund --no-audit "@openai/codex@${CODEX_VERSION}" \
 && npm cache clean --force \
 && mkdir -p /tmp/cx-check \
 && CODEX_HOME=/tmp/cx-check codex --version \
 && rm -rf /tmp/cx-check

# 3c) Antigravity CLI（ccbox --agent agy）。用 Google 自己的安装脚本：它按架构下载原生程序并核对 SHA-512，
#     默认装到 ~/.local/bin/agy。这里让它装进一个临时的家目录，再把程序挪到 /usr/local/bin、属于 root：
#     容器里的 dev 改不了它，它也没法自己更新（另有 AGY_CLI_DISABLE_AUTO_UPDATE，见下面的 ENV）；单独更新用 ccbox image build --only agy。
#     放在几个 agent 的最后：它失败时（比如下载地址连不上）前面的层都还在缓存里，再 build 一次很快。
ARG AGY_INSTALLER_SHA256
ARG AGY_VERSION=1.5.30
# 不传校验值时省略此客户端。显式传空值、错值或校验失败必须中止。
RUN if [ "${AGY_INSTALLER_SHA256+x}" != x ]; then exit 0; fi; \
    mkdir -p /tmp/agy-home \
 && test "${#AGY_INSTALLER_SHA256}" -eq 64 \
 && printf '%s\n' "$AGY_INSTALLER_SHA256" | grep -Eq '^[0-9a-f]{64}$' \
 && curl --proto '=https' --proto-redir '=https' -fsSL https://antigravity.google/cli/install.sh -o /tmp/agy-install.sh \
 && printf '%s  %s\n' "$AGY_INSTALLER_SHA256" /tmp/agy-install.sh | sha256sum -c - \
 && HOME=/tmp/agy-home bash /tmp/agy-install.sh \
 && install -m 0755 /tmp/agy-home/.local/bin/agy /usr/local/bin/agy \
 && rm -rf /tmp/agy-install.sh /tmp/agy-home \
 && mkdir -p /tmp/agy-check \
 && HOME=/tmp/agy-check AGY_CLI_DISABLE_AUTO_UPDATE=true agy --version > /tmp/agy-check/ver \
 && python3 -IB -c 'import re,sys; v=sys.argv[1]; sys.exit(0 if re.fullmatch("[0-9][A-Za-z0-9.+_-]*",v) and v in re.findall(r"(?<![A-Za-z0-9.+_-])v?([0-9][A-Za-z0-9.+_-]*)",sys.stdin.read()) else 1)' "$AGY_VERSION" < /tmp/agy-check/ver \
 && rm -rf /tmp/agy-check \
 || { echo 'Check AGY_INSTALLER_SHA256 (64 lowercase hex digits), installer and AGY_VERSION. Omit the installer argument to skip agy.' >&2; exit 1; }

# 3d) Cursor CLI（ccbox --agent cursor，命令叫 cursor-agent）。用 Cursor 自己的安装脚本：它按架构下载一整个
#     目录（自带 Node 运行时、ripgrep，五百多 MB），放在 ~/.local/share/cursor-agent/versions/<版本>/ 下，
#     再在 ~/.local/bin 里建软链接。这里让它装进一个临时的家目录，再把整个目录挪到 /opt/cursor-agent、属于 root，
#     /usr/local/bin/cursor-agent 指过去。安装脚本换了目录布局时让构建失败，而不是装出一个跑不起来的东西。
ARG CURSOR_INSTALLER_SHA256
ARG CURSOR_VERSION=2026.12.10-bbb5732
# 不传校验值时省略此客户端。显式传空值、错值或校验失败必须中止。
RUN if [ "${CURSOR_INSTALLER_SHA256+x}" != x ]; then exit 0; fi; \
    mkdir -p /tmp/cursor-home \
 && test "${#CURSOR_INSTALLER_SHA256}" -eq 64 \
 && printf '%s\n' "$CURSOR_INSTALLER_SHA256" | grep -Eq '^[0-9a-f]{64}$' \
 && curl --proto '=https' --proto-redir '=https' -fsSL https://cursor.com/install -o /tmp/cursor-install.sh \
 && printf '%s  %s\n' "$CURSOR_INSTALLER_SHA256" /tmp/cursor-install.sh | sha256sum -c - \
 && HOME=/tmp/cursor-home bash /tmp/cursor-install.sh \
 && t="$(readlink -f /tmp/cursor-home/.local/bin/cursor-agent)" \
 && case "$t" in \
      /tmp/cursor-home/.local/share/cursor-agent/*) ;; \
      *) echo "cursor-agent 的安装布局和预期的不一样：$t" >&2; exit 1 ;; \
    esac \
 && mv /tmp/cursor-home/.local/share/cursor-agent /opt/cursor-agent \
 && chown -R root:root /opt/cursor-agent \
 && chmod -R a+rX,go-w /opt/cursor-agent \
 && ln -s "/opt/cursor-agent/${t#/tmp/cursor-home/.local/share/cursor-agent/}" /usr/local/bin/cursor-agent \
 && rm -rf /tmp/cursor-install.sh /tmp/cursor-home \
 && mkdir -p /tmp/cursor-check \
 && HOME=/tmp/cursor-check cursor-agent --version > /tmp/cursor-check/ver \
 && python3 -IB -c 'import re,sys; v=sys.argv[1]; sys.exit(0 if re.fullmatch("[0-9][A-Za-z0-9.+_-]*",v) and v in re.findall(r"(?<![A-Za-z0-9.+_-])v?([0-9][A-Za-z0-9.+_-]*)",sys.stdin.read()) else 1)' "$CURSOR_VERSION" < /tmp/cursor-check/ver \
 && rm -rf /tmp/cursor-check \
 || { echo 'Check CURSOR_INSTALLER_SHA256 (64 lowercase hex digits), installer and CURSOR_VERSION. Omit the installer argument to skip cursor.' >&2; exit 1; }
LABEL ccbox.agents="claude codex${AGY_INSTALLER_SHA256:+ agy}${CURSOR_INSTALLER_SHA256:+ cursor}"

# 4) 普通用户 dev（agent 不用 root 跑）。
#    各 agent 的配置目录先建好并交给 dev：第一次挂上去的空卷会沿用这里的属主，否则 dev 写不进去。
RUN userdel -r node 2>/dev/null || true \
 && useradd -m -u 1000 -s /bin/bash dev \
 && mkdir -p /home/dev/.claude /home/dev/.codex /home/dev/.gemini /home/dev/.cursor \
 && chown -R dev:dev /home/dev \
 && git config --system --add safe.directory '*' \
 && git config --system init.defaultBranch main

# 5) ccbox 自己的脚本和默认设置
#    /etc/claude-code/ 下是「托管」配置，属于 root，容器里的 CC 改不了：
#    CLAUDE.md 告诉 CC 它在什么环境里；managed-settings.json 关掉 claude.ai 连接器
#    （Google Drive、Canva 这些），免得容器里的会话碰到你账号里的数据。
COPY --chmod=0755 image/bin/entrypoint.sh image/bin/init-firewall.sh image/bin/dev-init.sh /opt/ccbox/
COPY --chmod=0644 image/seed/settings.json image/seed/CLAUDE.md image/seed/codex-config.toml image/seed/agy-settings.json /opt/ccbox/seed/
COPY --chmod=0644 image/bin/guide.py image/policy/guide.md /opt/ccbox/
COPY --chmod=0644 image/policy/container-AGENTS.md /etc/claude-code/CLAUDE.md
COPY --chmod=0644 image/policy/managed-settings.json /etc/claude-code/managed-settings.json
#    Claude Code 启动前把当前项目目录记成「信任」（dev-init.sh 调用，原因见脚本开头）
COPY --chmod=0644 image/trust/claude-trust.py /opt/ccbox/claude/trust.py
#    Codex 没有 /etc 下的托管说明文件，它的环境说明由 dev-init.sh 每次启动时放进 ~/.codex/AGENTS.md
COPY --chmod=0644 image/policy/container-AGENTS.md /opt/ccbox/codex/AGENTS.md
COPY --chmod=0644 image/trust/codex-trust.py /opt/ccbox/codex/trust.py
#    agy 同理：同一份环境说明放进 ~/.gemini/AGENTS.md（它的全局规则文件），信任记录写进它的 settings.json
COPY --chmod=0644 image/policy/container-AGENTS.md /opt/ccbox/agy/AGENTS.md
COPY --chmod=0644 image/trust/agy-trust.py /opt/ccbox/agy/trust.py
#    Cursor 从项目向上查找 .cursor/rules。项目通常不在 HOME 下，使用镜像根的只读祖先规则。
COPY --chmod=0644 image/trust/cursor-trust.py /opt/ccbox/cursor/trust.py
# COPY --chmod 会把它顺手建的目录也设成同样权限（0644，普通用户进不去），这里改回 0755，
# 再以 dev 身份读一遍，读不到就让构建失败
RUN mkdir -p /.cursor/rules \
 && { printf '%s\n' '---' 'alwaysApply: true' '---'; cat /opt/ccbox/codex/AGENTS.md; } > /.cursor/rules/ccbox.mdc \
 && chmod 0444 /.cursor/rules/ccbox.mdc \
 && chmod 0755 /.cursor /.cursor/rules /opt/ccbox /opt/ccbox/seed /opt/ccbox/claude /opt/ccbox/codex /opt/ccbox/agy /opt/ccbox/cursor /etc/claude-code \
 && setpriv --reuid=dev --regid=dev --init-groups -- \
      cat /opt/ccbox/seed/settings.json /opt/ccbox/seed/CLAUDE.md /opt/ccbox/seed/codex-config.toml \
          /opt/ccbox/guide.py /opt/ccbox/guide.md /opt/ccbox/seed/agy-settings.json \
          /.cursor/rules/ccbox.mdc /opt/ccbox/claude/trust.py \
          /opt/ccbox/codex/AGENTS.md /opt/ccbox/codex/trust.py \
          /opt/ccbox/agy/AGENTS.md /opt/ccbox/agy/trust.py /opt/ccbox/cursor/trust.py \
          /etc/claude-code/CLAUDE.md /etc/claude-code/managed-settings.json >/dev/null

ENV CLAUDE_CONFIG_DIR=/home/dev/.claude \
    CODEX_HOME=/home/dev/.codex \
    DISABLE_AUTOUPDATER=1 \
    AGY_CLI_DISABLE_AUTO_UPDATE=true \
    AGY_CLI_FORCE_FILE_TOKEN_STORAGE=true \
    AGENT_CLI_CREDENTIAL_STORE=file \
    NO_OPEN_BROWSER=1 \
    SHELL=/bin/bash \
    NPM_CONFIG_PREFIX=/home/dev/.npm-global \
    PATH=/home/dev/.local/bin:/home/dev/.npm-global/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    CCBOX=1

WORKDIR /home/dev
# 入口以 root 启动只是为了装防火墙，随后立刻降成 dev（见 entrypoint.sh）
ENTRYPOINT ["/opt/ccbox/entrypoint.sh"]
CMD ["claude"]
