# k3s with the NVIDIA container runtime, for the T4 machine.
# Built by scripts/studio-up.sh, which passes the pins from versions.env.
ARG K3S_IMAGE
ARG CUDA_IMAGE
FROM $K3S_IMAGE AS k3s
FROM $CUDA_IMAGE
ARG NVIDIA_TOOLKIT_VERSION
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl gpg \
    && curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg \
    && curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list | \
      sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
      > /etc/apt/sources.list.d/nvidia-container-toolkit.list \
    && apt-get update && apt-get install -y --no-install-recommends \
      nvidia-container-toolkit=$NVIDIA_TOOLKIT_VERSION \
      nvidia-container-toolkit-base=$NVIDIA_TOOLKIT_VERSION \
      libnvidia-container-tools=$NVIDIA_TOOLKIT_VERSION \
      libnvidia-container1=$NVIDIA_TOOLKIT_VERSION \
    && rm -rf /var/lib/apt/lists/*
# k3s finds nvidia-container-runtime on its own and writes its containerd config,
# so "nvidia-ctk runtime configure" is not needed here.
# Only /bin is copied: the rest of the k3s image is certificates and time zones,
# and the CUDA base has its own.
COPY --from=k3s /bin /bin
VOLUME /var/lib/kubelet
VOLUME /var/lib/rancher/k3s
VOLUME /var/lib/cni
VOLUME /var/log
ENV PATH="$PATH:/bin/aux"
ENTRYPOINT ["/bin/k3s"]
CMD ["agent"]
