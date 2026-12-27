# Build context: repository root.  docker build -f apps/control/Dockerfile .
FROM node:22-slim AS build
WORKDIR /repo
COPY package.json package-lock.json ./
COPY apps/control/package.json apps/control/
COPY apps/web/package.json apps/web/
RUN npm ci --workspace apps/control
COPY apps/control apps/control
RUN npm run build --workspace apps/control \
 && npm prune --omit=dev --workspace apps/control

FROM node:22-slim
ENV NODE_ENV=production
WORKDIR /repo
COPY --from=build /repo/node_modules node_modules
COPY --from=build /repo/apps/control/package.json apps/control/package.json
COPY --from=build /repo/apps/control/dist apps/control/dist
# Where uploaded files go (EURUS_PLATFORM_OBJECT_DIR in compose). Created here and owned by the app user, so a new
# Docker volume mounted on it starts with that owner and the app can write to it (decision D-7t).
RUN mkdir -p /data/objects && chown 10001 /data/objects
USER 10001
EXPOSE 8080
CMD ["node", "apps/control/dist/main.js"]
