FROM python:3.12
# Install Helm
ARG HELM_VERSION=v3.20.2
RUN apt-get update && \
    apt-get install -y curl && \
    curl -fsSL https://raw.githubusercontent.com/helm/helm/${HELM_VERSION}/scripts/get-helm-3 | \
    DESIRED_VERSION=${HELM_VERSION} bash
COPY ./common-utils/requirements.txt /tmp/requirements.txt
RUN pip install -r ./tmp/requirements.txt
ADD ./operator /operator
ADD ./common-utils/helm_api.py /operator/helm_api.py
ADD ./common-utils/operator_utils.py /operator/operator_utils.py
CMD kopf run --all-namespaces /operator/cooperative_trajectory_planner_operator.py