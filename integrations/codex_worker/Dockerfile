FROM node:22-bookworm-slim AS codex-package
ARG CODEX_VERSION=0.171.0-alpha.13.2
RUN npm install --prefix /opt/package --ignore-scripts --no-audit --no-fund @openai/codex@${CODEX_VERSION}
FROM codex-package AS codex
# Preserve the entire official platform package, including resource directories.
RUN node -e "const fs=require('fs'),p='/opt/package/node_modules/@openai/codex-linux-x64/vendor/x86_64-unknown-linux-musl'; for(const f of ['bin/codex','bin/codex-code-mode-host','codex-resources/bwrap','codex-path/rg']) if(!fs.existsSync(p+'/'+f)) throw Error('missing companion '+f); fs.cpSync(p,'/opt/codex',{recursive:true}); for(const [a,b] of [['bin/codex','codex'],['bin/codex-code-mode-host','codex-code-mode-host'],['codex-resources/bwrap','bwrap'],['codex-path/rg','rg']]) fs.symlinkSync('/opt/codex/'+a,'/opt/codex/'+b)"

FROM node:22-bookworm-slim
RUN apt-get update && apt-get install --no-install-recommends -y ca-certificates git bash python3 python3-venv procps curl make g++ \
    && rm -rf /var/lib/apt/lists/* && mkdir -p /native /state /workspaces && chmod 755 /native /workspaces && chmod 700 /state
COPY --from=codex /opt/codex /opt/codex
WORKDIR /service
COPY integrations/codex_worker/*.mjs ./
COPY integrations/codex_worker/projects.py integrations/codex_worker/project-* ./
COPY integrations/codex_worker/hooks ./hooks
RUN sed -i 's/\r$//' project-* hooks/pre-receive && chmod 755 project-* hooks/pre-receive
ENV PATH=/opt/codex:/usr/local/bin:/usr/bin:/bin
EXPOSE 9130
HEALTHCHECK --interval=30s --timeout=3s CMD node -e "fetch('http://127.0.0.1:9130/health').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"
CMD ["node", "server.mjs"]
