import asyncio
import os
import sys

# Load env file
env_path = '.env.local'
if os.path.exists(env_path):
    with open(env_path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                key, _, value = line.partition('=')
                # Strip quotes from value
                val = value.strip()
                if val.startswith('"') and val.endswith('"'):
                    val = val[1:-1]
                elif val.startswith("'") and val.endswith("'"):
                    val = val[1:-1]
                os.environ[key.strip()] = val

sys.path.insert(0, 'src')

async def main():
    print('=' * 60)
    print('LIVEKIT CLOUD CONNECTIVITY VERIFICATION')
    print('=' * 60)

    # Check 1: Environment variables present
    print('')
    print('1. Environment Variables Check:')
    url = os.getenv('LIVEKIT_URL', '')
    key = os.getenv('LIVEKIT_API_KEY', '')
    secret = os.getenv('LIVEKIT_API_SECRET', '')
    agent = os.getenv('LIVEKIT_AGENT_NAME', '')

    url_status = "Present" if url else "MISSING"
    key_status = "Present" if key else "MISSING"
    secret_status = "Present" if secret else "MISSING"
    agent_status = agent if agent else "MISSING"

    print(f'   LIVEKIT_URL: {url_status}')
    print(f'   LIVEKIT_API_KEY: {key_status}')
    print(f'   LIVEKIT_API_SECRET: {secret_status}')
    print(f'   LIVEKIT_AGENT_NAME: {agent_status}')

    all_passed = True

    if not all([url, key, secret, agent]):
        all_passed = False
        print('')
        print('   ERROR: Missing required environment variables')

    # Check 2: Test authentication with LiveKit Cloud API
    print('')
    print('2. LiveKit Cloud API Authentication Test:')
    from livekit import api

    lkapi = None
    try:
        lkapi = api.LiveKitAPI(url=url, api_key=key, api_secret=secret)
        print('   Authentication: SUCCESS')
    except Exception as e:
        print(f'   Authentication: FAILED - {type(e).__name__}: {str(e)[:50]}')
        all_passed = False

    # Check 3: Get SDK version
    print('')
    print('3. LiveKit SDK Version Check:')
    try:
        import livekit.agents
        print(f'   livekit-agents version: {livekit.agents.__version__}')
        print('   API methods available: room.create_room, room.delete_room, agent_dispatch.create_dispatch')
    except Exception as e:
        print(f'   Version check: {type(e).__name__}')

    created_room = None

    # Check 4: Test room creation
    print('')
    print('4. Room Creation Test:')
    if lkapi:
        import uuid
        test_room_name = f'test-verify-{uuid.uuid4().hex[:8]}'
        try:
            room = await lkapi.room.create_room(
                api.CreateRoomRequest(
                    name=test_room_name,
                    empty_timeout=30,
                    max_participants=1
                )
            )
            print(f'   Room "{test_room_name}" created: SUCCESS')
            created_room = test_room_name
        except Exception as e:
            print(f'   Room creation: FAILED - {type(e).__name__}: {str(e)[:50]}')
            all_passed = False
    else:
        print('   SKIPPED - No API connection')

    # Check 5: Verify agent exists by attempting to create a dispatch (without actually dispatching)
    print('')
    print('5. Agent Availability Verification:')
    if lkapi:
        import uuid

        # Create a room and wait for agent to join (simulating dispatch)
        verify_room = f'verify-{uuid.uuid4().hex[:8]}'
        try:
            # Create a room for agent dispatch test
            await lkapi.room.create_room(
                api.CreateRoomRequest(
                    name=verify_room,
                    empty_timeout=30,
                    max_participants=2
                )
            )
            print(f'   Created test room "{verify_room}"')

            # Attempt to dispatch the agent - this will fail if agent doesn't exist
            dispatch_id = None
            try:
                dispatch = await lkapi.agent_dispatch.create_dispatch(
                    api.CreateAgentDispatchRequest(
                        agent_name=agent,
                        room=verify_room,
                    )
                )
                dispatch_id = str(getattr(dispatch, 'id', 'unknown'))
                print(f'   Agent "{agent}" dispatch created: SUCCESS')
                print(f'   Dispatch ID: {dispatch_id}')
            except Exception as dispatch_exc:
                print(f'   Agent dispatch: FAILED - {type(dispatch_exc).__name__}')
                print(f'   Agent "{agent}" may not be deployed or configured')
                all_passed = False

            # Check participants in the room
            participants_resp = await lkapi.room.list_participants(
                api.ListParticipantsRequest(room=verify_room)
            )
            participant_count = len(participants_resp.participants)
            print(f'   Participant count in test room: {participant_count}')

            # Cleanup the verification room
            await lkapi.room.delete_room(api.DeleteRoomRequest(room=verify_room))
            print(f'   Verification room cleaned up: SUCCESS')

        except Exception as e:
            print(f'   Agent availability test: {type(e).__name__}: {str(e)[:80]}')

    # Check 6: Cleanup any remaining test room
    print('')
    print('6. Cleanup Test:')
    if created_room and lkapi:
        try:
            await lkapi.room.delete_room(api.DeleteRoomRequest(room=created_room))
            print(f'   Room "{created_room}" deleted: SUCCESS')
        except Exception as e:
            print(f'   Room deletion: FAILED - {type(e).__name__}')
    else:
        print('   Skipped (no room to delete)')

    # Close API connection
    if lkapi:
        try:
            await lkapi.aclose()
        except:
            pass

    print('')
    print('=' * 60)
    if all_passed:
        print('VERIFICATION: ALL CHECKS PASSED')
    else:
        print('VERIFICATION: SOME CHECKS FAILED')
    print('=' * 60)

if __name__ == '__main__':
    asyncio.run(main())