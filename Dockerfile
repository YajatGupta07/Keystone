# The keystone ui web app, shared online (Render, or any host that sets $PORT).
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .
RUN uv sync --frozen --no-dev
ENV PATH="/app/.venv/bin:$PATH" PORT=8770 KEYSTONE_PROFILE=groq
# Render sets RENDER_EXTERNAL_HOSTNAME; elsewhere set KEYSTONE_UI_SHARE to the site's address.
CMD ["sh", "-c", "exec keystone ui --no-open --share \"${KEYSTONE_UI_SHARE:-$RENDER_EXTERNAL_HOSTNAME}\""]
