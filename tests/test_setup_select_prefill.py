"""Setup entity-select pre-fill (audit D4): every channel/role picker in
the setup panels must open showing the currently configured value(s) as
its defaults, and show nothing when nothing is configured."""

from types import SimpleNamespace

from profile_signature_contracts import SIGNATURE_CHANNELS_KEY
from sesh import PING_ROLE_ID_KEY, PRIVATE_CATEGORY_ID_KEY, VOICE_CHANNELS_KEY
from setup_shared import GAME_CHANNEL
from setup_views import (
    AnnouncementRoleSelect,
    ChannelConfigView,
    ConfiguredChannelSelect,
    ErrorLogChannelSelect,
    SeshCategorySelect,
    SeshRoleSelect,
    SeshSetupView,
    SeshVoiceSelect,
    SignatureChannelSelect,
    SignatureSetupView,
)


def _defaults(select):
    return [(value.id, value.type.value) for value in select.default_values]


def _view(**kwargs):
    return SimpleNamespace(**kwargs)


def test_error_log_channel_select_prefills_configured_channel():
    select = ErrorLogChannelSelect(_view(), configured_id=123)
    assert _defaults(select) == [(123, "channel")]


def test_error_log_channel_select_empty_without_config():
    select = ErrorLogChannelSelect(_view())
    assert _defaults(select) == []


def test_configured_channel_select_prefills_configured_channel():
    view = _view(purpose=GAME_CHANNEL)
    select = ConfiguredChannelSelect(view, configured_id=456)
    assert _defaults(select) == [(456, "channel")]
    assert _defaults(ConfiguredChannelSelect(view)) == []


def test_announcement_role_select_prefills_configured_role():
    select = AnnouncementRoleSelect(_view(), configured_id=789)
    assert _defaults(select) == [(789, "role")]
    assert _defaults(AnnouncementRoleSelect(_view())) == []


def test_sesh_voice_select_prefills_all_rooms_capped_at_max():
    ids = list(range(1000, 1030))
    select = SeshVoiceSelect(_view(), configured_ids=ids)
    defaults = _defaults(select)
    assert len(defaults) == 25
    assert defaults[0] == (1000, "channel")
    assert _defaults(SeshVoiceSelect(_view())) == []


def test_sesh_role_and_category_selects_prefill():
    role = SeshRoleSelect(_view(), configured_id=55)
    assert _defaults(role) == [(55, "role")]
    category = SeshCategorySelect(_view(), configured_id=66)
    assert _defaults(category) == [(66, "channel")]
    assert _defaults(SeshRoleSelect(_view())) == []
    assert _defaults(SeshCategorySelect(_view())) == []


def test_signature_channel_select_prefills_all_channels_capped():
    ids = list(range(2000, 2030))
    select = SignatureChannelSelect(_view(), configured_ids=ids)
    assert len(_defaults(select)) == 25
    assert _defaults(select)[0] == (2000, "channel")
    assert _defaults(SignatureChannelSelect(_view())) == []


def test_sesh_setup_view_passes_config_to_its_selects():
    view = SeshSetupView(
        SimpleNamespace(),
        1,
        2,
        sesh_config={
            VOICE_CHANNELS_KEY: [11, 22],
            PING_ROLE_ID_KEY: 33,
            PRIVATE_CATEGORY_ID_KEY: 44,
        },
    )
    by_type = {type(item): item for item in view.children}
    assert _defaults(by_type[SeshVoiceSelect]) == [
        (11, "channel"),
        (22, "channel"),
    ]
    assert _defaults(by_type[SeshRoleSelect]) == [(33, "role")]
    assert _defaults(by_type[SeshCategorySelect]) == [(44, "channel")]


def test_signature_setup_view_passes_config_to_channel_select():
    view = SignatureSetupView(
        SimpleNamespace(),
        1,
        2,
        {SIGNATURE_CHANNELS_KEY: [77, 88]},
    )
    select = next(
        item for item in view.children if isinstance(item, SignatureChannelSelect)
    )
    assert _defaults(select) == [(77, "channel"), (88, "channel")]


def test_channel_config_view_passes_config_to_its_selects():
    from setup_shared import ANNOUNCEMENT_CHANNEL

    view = ChannelConfigView(
        SimpleNamespace(),
        1,
        2,
        ANNOUNCEMENT_CHANNEL,
        configured_channel=101,
        configured_role_id=202,
    )
    by_type = {type(item): item for item in view.children}
    assert _defaults(by_type[ConfiguredChannelSelect]) == [(101, "channel")]
    assert _defaults(by_type[AnnouncementRoleSelect]) == [(202, "role")]
