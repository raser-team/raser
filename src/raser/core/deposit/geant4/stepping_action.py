from raser.core.deposit.geant4.g4ppyy_runtime import g4b

g4b.include("G4UserSteppingAction.hh")

class GeneralSteppingAction(g4b.G4UserSteppingAction):
    "My Stepping Action"
    def __init__(self, eventAction, observers=None, owners=None):
        super().__init__()
        self.fEventAction = eventAction
        # owners: the slot or object each Geant4 volume belongs to, by volume
        # name (raser.core.deposit.vis_focus.geant4_volumes); the observers
        # see the steps of a volume under the name of its owner
        self.owners = {} if owners is None else dict(owners)
        # observers: the entry points of experiment scripts; those with a
        # step method see the steps taken in the volumes they watch
        self.observers = [
            observer for observer in (observers or []) if hasattr(observer, "step")
        ]

    def UserSteppingAction(self, step):
        edep = step.GetTotalEnergyDeposit()
        point_pre  = step.GetPreStepPoint()
        point_post = step.GetPostStepPoint()
        point_in   = point_pre.GetPosition()
        point_out  = point_post.GetPosition()
        volume = point_pre.GetTouchable().GetVolume().GetLogicalVolume()
        self.volume_name = str(volume.GetName())

        # a step belongs to the slot its front point lies in; one of exactly
        # zero energy makes no pairs and is not kept (a NaN still is, and is
        # refused with its event)
        if edep != 0 and self.volume_name in self.fEventAction.slots:
            track = step.GetTrack()
            self.fEventAction.RecordDevice(
                self.volume_name,
                edep,
                point_in,
                point_out,
                point_pre.GetGlobalTime(),
                int(track.GetTrackID()),
                int(track.GetParentID()),
                int(track.GetDefinition().GetPDGEncoding()),
            )
        # the observers watch slots and objects alike; the step is given
        # under the name of the slot or object its volume belongs to, at its
        # middle [um] in the world, and at the global time of its start [s]
        owner = self.owners.get(self.volume_name)
        if owner is None:
            return
        for observer in self.observers:
            if owner not in observer.watched:
                continue
            observer.step(
                self.fEventAction.event_number,
                owner,
                edep,
                (point_in.getX() + point_out.getX()) * 500,
                (point_in.getY() + point_out.getY()) * 500,
                (point_in.getZ() + point_out.getZ()) * 500,
                point_pre.GetGlobalTime() / g4b.s,
            )
