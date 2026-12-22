from datetime import datetime, timedelta, timezone

from finops.checks import Config, idle_sagemaker_endpoints
from finops.prices import Prices

REGION = "us-east-1"
NOW = Config(min_resource_age_days=0, idle_window_days=14)
OLD = datetime.now(timezone.utc) - timedelta(days=30)


class _Pager:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, **_):
        yield from self.pages


class StubSageMaker:
    def __init__(self, endpoints):
        self.endpoints = endpoints

    def get_paginator(self, name):
        assert name == "list_endpoints"
        return _Pager([{"Endpoints": [{"EndpointName": n} for n in self.endpoints]}])

    def describe_endpoint(self, EndpointName):
        return self.endpoints[EndpointName]


class StubCloudWatch:
    def __init__(self, metrics):
        self.metrics = metrics

    def get_metric_statistics(self, **kwargs):
        name = kwargs["Dimensions"][0]["Value"]
        values = self.metrics.get(name)
        if values is None:
            return {"Datapoints": []}
        return {"Datapoints": [{"Sum": v} for v in values]}


class StubSession:
    def __init__(self, sagemaker, cloudwatch):
        self._sm = sagemaker
        self._cw = cloudwatch

    def client(self, name, **_):
        return self._sm if name == "sagemaker" else self._cw


def test_idle_sagemaker_requires_zero_invocations_and_treats_missing_as_unknown():
    sm = StubSageMaker({
        "idle-ep": {"EndpointStatus": "InService", "CreationTime": OLD},
        "busy-ep": {"EndpointStatus": "InService", "CreationTime": OLD},
        "unknown-ep": {"EndpointStatus": "InService", "CreationTime": OLD},
        "creating-ep": {"EndpointStatus": "Creating", "CreationTime": OLD},
    })
    cw = StubCloudWatch({"idle-ep": [0, 0], "busy-ep": [4], "unknown-ep": None})
    found = idle_sagemaker_endpoints(StubSession(sm, cw), REGION, NOW, Prices())
    assert {f.resource_id for f in found} == {"idle-ep"}
    assert found[0].action is None
