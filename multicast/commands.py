from functools import partial

from . import artifacts, cohorts, transmission

HANDLERS = {
    'create_channel': transmission.create,
    'bind_transmitter': transmission.bind,
    'send': transmission.send,
    'preserve': transmission.preserve,
    'advance': transmission.advance,
    'create_cohort': cohorts.create,
    'enroll': cohorts.enroll,
    'seal': cohorts.seal,
    'ack': cohorts.ack,
    'grant_repair': partial(artifacts.grant, kind='repair'),
    'grant_loss': partial(artifacts.grant, kind='loss'),
    'revoke_artifact_grant': artifacts.revoke,
    'repair': partial(artifacts.deliver, kind='repair'),
    'declare_loss': partial(artifacts.deliver, kind='loss'),
}

