"""Configurable boundaries for outbound social contact and audience-specific voice."""


def friend_allowed(mode, state, qq):
    if qq in state.get('denied', {}):
        return False
    return qq in state.get('allowed', {}) or mode == 'all' and state.get('auto_approve_all', True)


def allow_balance_action(action, enabled):
    return enabled or action.get('kind') != 'help'


def may_swear(mode, private):
    return mode == 'on' or mode == 'private_only' and private
