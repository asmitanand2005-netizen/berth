## Images
k3s-gpu                    local                     8d4dcaf1cd19   16 hours ago   791MB
## Dockerfiles
/teamspace/studios/this_studio/k3s-gpu/Dockerfile
## Commands
curl -s https://raw.githubusercontent.com/k3d-io/k3d/main/install.sh | bash\
k3d cluster create test\
: 1798048780:0;k3d version && kubectl version --client
: 1798048822:0;command -v k3d || curl -s https://raw.githubusercontent.com/k3d-io/k3d/main/install.sh | bash\
k3d cluster delete test 2>/dev/null; true
COPY device-plugin-daemonset.yaml /var/lib/rancher/k3s/server/manifests/nvidia-device-plugin-daemonset.yaml\
cat > device-plugin-daemonset.yaml <<'EOF'\
  name: nvidia-device-plugin-daemonset\
      name: nvidia-device-plugin-ds\
        name: nvidia-device-plugin-ds\
      - image: nvcr.io/nvidia/k8s-device-plugin:v0.15.0-rc.2\
        name: nvidia-device-plugin-ctr\
        - name: device-plugin\
          mountPath: /var/lib/kubelet/device-plugins\
      - name: device-plugin\
          path: /var/lib/kubelet/device-plugins\
: 1798048928:0;docker build -t k3s-gpu:local .
: 1798049030:0;k3d cluster create gputest --image=k3s-gpu:local --gpus=1\
: 1798049215:0;k3d cluster delete gputest
  cat ~/.zsh_history ~/.bash_history 2>/dev/null | grep -aEi "k3d|docker build|device-plugin"\
## Image layers
### k3s-gpu:local
CMD ["agent"]
ENTRYPOINT ["/bin/k3s"]
ENV PATH=/usr/local/nvidia/bin:/usr/local/cuda/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/bin/aux
VOLUME [/var/log]
VOLUME [/var/lib/cni]
VOLUME [/var/lib/rancher/k3s]
VOLUME [/var/lib/kubelet]
COPY device-plugin-daemonset.yaml /var/lib/rancher/k3s/server/manifests/nvidia-device-plugin-daemonset.yaml # buildkit
COPY /bin /bin # buildkit
COPY / / --exclude=/bin # buildkit
RUN /bin/sh -c apt-get update && apt-get install -y curl gpg     && curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg     && curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list |       sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' |       tee /etc/apt/sources.list.d/nvidia-container-toolkit.list     && apt-get update && apt-get install -y nvidia-container-toolkit     && nvidia-ctk runtime configure --runtime=containerd # buildkit
ENV NVIDIA_DRIVER_CAPABILITIES=compute,utility
ENV NVIDIA_VISIBLE_DEVICES=all
COPY NGC-DL-CONTAINER-LICENSE / # buildkit
ENV LD_LIBRARY_PATH=/usr/local/nvidia/lib:/usr/local/nvidia/lib64
ENV PATH=/usr/local/nvidia/bin:/usr/local/cuda/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
RUN |1 TARGETARCH=amd64 /bin/sh -c echo "/usr/local/nvidia/lib" >> /etc/ld.so.conf.d/nvidia.conf     && echo "/usr/local/nvidia/lib64" >> /etc/ld.so.conf.d/nvidia.conf # buildkit
RUN |1 TARGETARCH=amd64 /bin/sh -c apt-get update && apt-get install -y --no-install-recommends     cuda-cudart-12-4=${NV_CUDA_CUDART_VERSION}     ${NV_CUDA_COMPAT_PACKAGE}     && rm -rf /var/lib/apt/lists/* # buildkit
ENV CUDA_VERSION=12.4.1
RUN |1 TARGETARCH=amd64 /bin/sh -c apt-get update && apt-get install -y --no-install-recommends     gnupg2 curl ca-certificates &&     curl -fsSLO https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2204/${NVARCH}/cuda-keyring_1.1-1_all.deb &&     dpkg -i cuda-keyring_1.1-1_all.deb &&     apt-get purge --autoremove -y curl     && rm -rf /var/lib/apt/lists/* # buildkit
LABEL maintainer=NVIDIA CORPORATION <cudatools@nvidia.com>
ARG TARGETARCH
ENV NV_CUDA_COMPAT_PACKAGE=cuda-compat-12-4
ENV NV_CUDA_CUDART_VERSION=12.4.127-1
ENV NVIDIA_REQUIRE_CUDA=cuda>=12.4 brand=tesla,driver>=470,driver<471 brand=unknown,driver>=470,driver<471 brand=nvidia,driver>=470,driver<471 brand=nvidiartx,driver>=470,driver<471 brand=geforce,driver>=470,driver<471 brand=geforcertx,driver>=470,driver<471 brand=quadro,driver>=470,driver<471 brand=quadrortx,driver>=470,driver<471 brand=titan,driver>=470,driver<471 brand=titanrtx,driver>=470,driver<471 brand=tesla,driver>=525,driver<526 brand=unknown,driver>=525,driver<526 brand=nvidia,driver>=525,driver<526 brand=nvidiartx,driver>=525,driver<526 brand=geforce,driver>=525,driver<526 brand=geforcertx,driver>=525,driver<526 brand=quadro,driver>=525,driver<526 brand=quadrortx,driver>=525,driver<526 brand=titan,driver>=525,driver<526 brand=titanrtx,driver>=525,driver<526 brand=tesla,driver>=535,driver<536 brand=unknown,driver>=535,driver<536 brand=nvidia,driver>=535,driver<536 brand=nvidiartx,driver>=535,driver<536 brand=geforce,driver>=535,driver<536 brand=geforcertx,driver>=535,driver<536 brand=quadro,driver>=535,driver<536 brand=quadrortx,driver>=535,driver<536 brand=titan,driver>=535,driver<536 brand=titanrtx,driver>=535,driver<536
ENV NVARCH=x86_64
/bin/sh -c #(nop)  CMD ["/bin/bash"]
/bin/sh -c #(nop) ADD file:3bd10da0673e2e72cb06a1f64a9df49a36341df39b0f762e3d1b38ee4de296fa in / 
/bin/sh -c #(nop)  LABEL org.opencontainers.image.version=22.04
/bin/sh -c #(nop)  LABEL org.opencontainers.image.ref.name=ubuntu
/bin/sh -c #(nop)  ARG LAUNCHPAD_BUILD_ARCH
/bin/sh -c #(nop)  ARG RELEASE
