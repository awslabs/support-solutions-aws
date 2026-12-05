# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Multi-account support: account registry, authorization and the AWS client factory.

Import the submodules directly (accounts.factory, accounts.registry); this package
does not re-export anything so that importing it never touches AWS.
"""


def clear_caches() -> None:
    """Drop the process-wide state of the account modules: the organization registry and the caches of the account
    registry (listing, single accounts, external ids). Meant to be called by `api.deps.clear_caches` and by tests."""
    from accounts import factory, organizations

    organizations.reset_organization_registry()
    shared = factory.peek_client_factory()
    if shared is not None:
        shared.registry.invalidate_listing(all_views=True)
        shared.registry.invalidate_external_ids()
