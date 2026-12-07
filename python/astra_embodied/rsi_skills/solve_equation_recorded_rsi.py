def run(robo):
    import math
    import re
    __astra_rsi_match = re.search('(\\d+)\\s*\\+\\s*\\?\\s*=\\s*(\\d+)', robo.task)
    if __astra_rsi_match is not None:
        __astra_rsi_answer = int(__astra_rsi_match.group(2)) - int(__astra_rsi_match.group(1))
    else:
        __astra_rsi_match = re.search('(\\d+)\\s*\\*\\s*x\\s*([+-])\\s*(\\d+)\\s*=\\s*(\\d+)', robo.task)
        if __astra_rsi_match is not None:
            __astra_rsi_a = int(__astra_rsi_match.group(1))
            __astra_rsi_b = int(__astra_rsi_match.group(3))
            if __astra_rsi_match.group(2) == '-':
                __astra_rsi_b = -__astra_rsi_b
            __astra_rsi_numerator = int(__astra_rsi_match.group(4)) - __astra_rsi_b
            assert __astra_rsi_numerator % __astra_rsi_a == 0
            __astra_rsi_answer = __astra_rsi_numerator // __astra_rsi_a
        else:
            __astra_rsi_match = re.search('(\\d+)\\s*\\*\\s*x\\s*\\^\\s*2\\s*([+-])\\s*(\\d+)\\s*\\*\\s*x\\s*=\\s*(\\d+)', robo.task)
            if __astra_rsi_match is None:
                __astra_rsi_answer = -1
            else:
                __astra_rsi_a = int(__astra_rsi_match.group(1))
                __astra_rsi_b = int(__astra_rsi_match.group(3))
                if __astra_rsi_match.group(2) == '-':
                    __astra_rsi_b = -__astra_rsi_b
                __astra_rsi_c = -int(__astra_rsi_match.group(4))
                __astra_rsi_discriminant = __astra_rsi_b * __astra_rsi_b - 4 * __astra_rsi_a * __astra_rsi_c
                __astra_rsi_root = math.isqrt(__astra_rsi_discriminant)
                assert __astra_rsi_root * __astra_rsi_root == __astra_rsi_discriminant
                __astra_rsi_roots = []
                for __astra_rsi_numerator in (-__astra_rsi_b - __astra_rsi_root, -__astra_rsi_b + __astra_rsi_root):
                    if __astra_rsi_numerator >= 0 and __astra_rsi_numerator % (2 * __astra_rsi_a) == 0:
                        __astra_rsi_roots.append(__astra_rsi_numerator // (2 * __astra_rsi_a))
                assert __astra_rsi_roots and all((value == __astra_rsi_roots[0] for value in __astra_rsi_roots))
                __astra_rsi_answer = __astra_rsi_roots[0]
    assert 0 <= __astra_rsi_answer <= 9
    __astra_rsi_locate_0 = robo.locate(f'digit {__astra_rsi_answer}')
    __astra_rsi_holding = robo.holding
    if not any(__astra_rsi_holding.values()):
        __astra_rsi_arm = 'left' if __astra_rsi_locate_0.center_xyz[0] < 0.0 else 'right'
        __astra_rsi_yaw = -90.0 if __astra_rsi_arm == 'left' else 0.0
    assert __astra_rsi_locate_0.found and (not __astra_rsi_locate_0.ambiguous)
    __astra_rsi_center_0 = list(__astra_rsi_locate_0.center_xyz)
    __astra_rsi_arm = 'left' if __astra_rsi_center_0[0] < 0.0 else 'right'
    __astra_rsi_yaw = -90.0 if __astra_rsi_arm == 'left' else 0.0
    g = robo.set_gripper(__astra_rsi_arm, 'open')
    assert g is not None
    r = robo.move_to([__astra_rsi_center_0[0] + 1.2207359098006729e-05, __astra_rsi_center_0[1] + -3.3581800904521064e-05, __astra_rsi_center_0[2] + 0.1200075072322716], arm=__astra_rsi_arm, pitch=45, path='direct', yaw=__astra_rsi_yaw)
    assert r.ok, 'approach failed'
    r2 = robo.move_to([__astra_rsi_center_0[0] + 1.2207359098006729e-05, __astra_rsi_center_0[1] + -3.3581800904521064e-05, __astra_rsi_center_0[2] + 0.020007507232271626], arm=__astra_rsi_arm, pitch=45, path='direct', yaw=__astra_rsi_yaw)
    assert r2.ok, 'descend failed'
    g2 = robo.set_gripper(__astra_rsi_arm, 'close')
    assert g2.holding is not None, 'grasp failed'
    r3 = robo.move_to([__astra_rsi_center_0[0] + 1.2207359098006729e-05, __astra_rsi_center_0[1] + -3.3581800904521064e-05, __astra_rsi_center_0[2] + 0.1200075072322716], arm=__astra_rsi_arm, pitch=45, path='direct', yaw=__astra_rsi_yaw)
    assert r3.ok, 'lift failed'

    __astra_rsi_yaw = 0.0
    r = robo.move_to([0.05, 0.0, 0.905], arm=__astra_rsi_arm, pitch=45, path='direct', yaw=__astra_rsi_yaw)
    assert r.ok, 'transit failed'
    r2 = robo.move_to([0.05, 0.0, 0.815], arm=__astra_rsi_arm, pitch=45, path='direct', yaw=__astra_rsi_yaw)
    assert r2.ok, 'hover failed'
    g = robo.set_gripper(__astra_rsi_arm, 'open')
    assert g is not None
    r3 = robo.move_to([0.05, 0.0, 0.905], arm=__astra_rsi_arm, pitch=45, path='direct', yaw=__astra_rsi_yaw)
    assert r3.ok, 'retreat failed'

    r = robo.home('both')
    assert r.ok, 'home failed'
