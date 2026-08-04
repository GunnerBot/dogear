# dogear-web: build the Vite bundle, serve it from nginx.
#
# VITE_* variables are inlined at build time, so the API base URL and the
# dev-tenant identity arrive as build args (docker-compose passes them).
FROM node:22-alpine AS build

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci

COPY . .

ARG VITE_API_BASE_URL=http://localhost:8100
ARG VITE_BUSINESS_ID=00000000-0000-0000-0000-000000000001
ARG VITE_USER_ID=00000000-0000-0000-0000-000000000002
ENV VITE_API_BASE_URL=$VITE_API_BASE_URL \
    VITE_BUSINESS_ID=$VITE_BUSINESS_ID \
    VITE_USER_ID=$VITE_USER_ID

RUN npm run build

FROM nginx:alpine

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 80
