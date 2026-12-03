def run(robo):
    robo.set_gripper('left','open')
    g=robo.locate('red block')

    import json
    robo.set_gripper('left','open')
    g=robo.locate('red block')
    r=robo.move_to(list(g.center_xyz),arm='left',pitch=45,yaw=0,roll=0,path='line')
    c=robo.set_gripper('left','close')

    for p in [[0.0603,-0.0283,0.98],[0,0.05,0.98],[0,0.05,0.90],[0,0.05,0.83],[0,0.05,0.785]]:
        r=robo.move_to(p, arm='left', pitch=45, yaw=0, roll=0, path='line')
        assert r.ok, r
    robo.set_gripper('left','open')
    robo.move_to([0,0.05,0.98], arm='left', pitch=45, yaw=0, roll=0, path='line')
    robo.locate('red block')

    info=[]
    for c in ['red block','yellow block','blue block']:
        r=robo.locate(c)
        info.append((c,r.found,tuple(round(v,4) for v in r.center_xyz),r.ambiguous))
    s=robo.state()
    g={k:getattr(s,k) for k in dir(s) if not k.startswith('_') and not callable(getattr(s,k))}

    robo.set_gripper('left','open')
    g=robo.locate('yellow block');print(g)
    if g.found and not g.ambiguous:
        r=robo.move_to(list(g.center_xyz),arm='left',pitch=45,yaw=0,roll=0,path='line');print(r)
        robo.set_gripper('left','close')

    gx,gy=-0.202,-0.1144
    for p in [[gx,gy,0.98],[0.0,0.05,0.98],[0.0,0.05,0.90],[0.0,0.05,0.845],[0.0,0.05,0.825]]:
        r=robo.move_to(p,arm='left',pitch=45,yaw=0,roll=0,path='line')
    robo.set_gripper('left','open')
    r=robo.move_to([0.0,0.05,0.98],arm='left',pitch=45,yaw=0,roll=0,path='line')
    robo.locate('yellow block')
    robo.locate('red block')

    robo.set_gripper('left','open')
    g = robo.locate('blue block')
    p = g.center_xyz
    r = robo.move_to([p[0], p[1], p[2]], arm='left', pitch=45, yaw=0, roll=0, path='line')
    gr = robo.set_gripper('left','close')

    def mv(p):
        r=robo.move_to(p,arm='left',pitch=45,yaw=0,roll=0,path='line')
    mv([0.139,-0.119,0.98])
    mv([0.0,0.05,0.98])
    mv([0.0,0.05,0.92])
    mv([0.0,0.05,0.88])
    mv([0.0,0.05,0.865])
    robo.set_gripper('left','open')
    mv([0.0,0.05,0.98])
    robo.locate('blue block')
    robo.locate('yellow block')
    robo.locate('red block')

    r=robo.home('both')
