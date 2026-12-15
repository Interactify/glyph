/**
 * Which session the verification cards and the screenshot gallery belong to.
 *
 * The conversation cleared the verify store on an effect keyed on [sessionId, working_dir] — which
 * also fires when the pane MOUNTS. Entering chat from anywhere else (the project panel's session
 * list, which is where a project switch lands you, or Overview/Search/Settings) mounts the pane
 * without changing sessionId, so the clear ran AFTER App's read had filled the gallery and nothing
 * re-read it. Measured in the running app: setScreenshots(228) at t+52.352s, clear() at t+54.516s,
 * 0 images on screen.
 */
import { describe, it, expect, beforeEach } from 'vitest'
import { useVerify } from './verify'

beforeEach(() => useVerify.setState({ screenshots: [], report: null, session: null } as any))

describe('the verify store knows whose data it holds', () => {
  it('a second mount of the same session keeps what was just read', () => {
    useVerify.getState().setScreenshots('s1', [{ src: 'a.png', caption: '' }])
    useVerify.getState().enterSession('s1')
    expect(useVerify.getState().screenshots.length).toBe(1)
  })

  it('switching to another session drops it', () => {
    useVerify.getState().setScreenshots('s1', [{ src: 'a.png', caption: '' }])
    useVerify.getState().enterSession('s2')
    expect(useVerify.getState().screenshots.length).toBe(0)
  })

  it('entering a session before anything has been read clears whatever was there', () => {
    useVerify.setState({ screenshots: [{ src: 'old.png', caption: '' }] } as any)
    useVerify.getState().enterSession('s1')
    expect(useVerify.getState().screenshots.length).toBe(0)
  })

  it('a live screenshot during the run joins the session it arrived in', () => {
    useVerify.getState().enterSession('s1')
    useVerify.getState().addScreenshot('aGk=', 'forsiden')
    useVerify.getState().enterSession('s1')
    expect(useVerify.getState().screenshots.length).toBe(1)
  })
})
