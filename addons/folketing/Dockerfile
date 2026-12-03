ARG BUILD_FROM
FROM ${BUILD_FROM}

# python3 runs the server (stdlib only, Web Push signed in webpush.py); tailscale
# gives this add-on its own tailnet node + Funnel, in userspace networking (no TUN
# device, no host network). The same three packages as Trail Buddy.
RUN apk add --no-cache python3 tailscale ca-certificates

COPY www/ /www/
COPY server.py webpush.py run.sh /
RUN chmod a+x /run.sh && test -f /www/index.html

CMD [ "/run.sh" ]
