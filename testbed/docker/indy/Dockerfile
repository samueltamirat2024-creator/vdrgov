# Hyperledger Indy node (indy-node 1.13.2 on Ubuntu 20.04), built on Hyperledger's prebuilt image
# from the indy-node-container project. The image is amd64 only; compose sets platform: linux/amd64.
#
# Installing indy-node from the Hyperledger apt repository no longer works on focal: 1.12.6 has
# been removed, and indy-plenum 1.13.1 depends on ursa 0.3.2-1, which is published only for
# bionic (and needs libssl1.0.0, absent on focal).
ARG INDY_NODE_IMAGE=ghcr.io/hyperledger/indy-node-container/indy_node:1.13.2-ubuntu20-1.2.10
FROM ${INDY_NODE_IMAGE}
USER root
COPY start_node.sh /usr/local/bin/start_node.sh
RUN chmod +x /usr/local/bin/start_node.sh
EXPOSE 9701 9702
ENTRYPOINT ["/usr/local/bin/start_node.sh"]
