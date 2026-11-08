# Hyperledger Indy node (indy-node 1.12.x on Ubuntu 20.04).
# NOTE: built from the Hyperledger apt repository; check the repository line and package
# versions against https://github.com/hyperledger/indy-node before the first build.
FROM ubuntu:20.04
ARG INDY_NODE_VERSION=1.12.6
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y gnupg ca-certificates curl software-properties-common python3-pip \
 && apt-key adv --keyserver keyserver.ubuntu.com --recv-keys 9692C00E657DDE61 \
 && add-apt-repository "deb https://hyperledger.jfrog.io/artifactory/indy focal stable" \
 && apt-get update \
 && apt-get install -y indy-node=${INDY_NODE_VERSION} \
 && rm -rf /var/lib/apt/lists/*
COPY start_node.sh /usr/local/bin/start_node.sh
RUN chmod +x /usr/local/bin/start_node.sh
EXPOSE 9701 9702
ENTRYPOINT ["/usr/local/bin/start_node.sh"]
